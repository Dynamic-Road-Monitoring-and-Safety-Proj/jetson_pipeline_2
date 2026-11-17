#!/usr/bin/env python3
"""Pipeline 2 main: camera -> YOLO -> tracker -> fusion(GPS+IMU) -> batches.

Runs forever until SIGTERM/SIGINT (or power loss). Meant to be started by
systemd at boot (Restart=always) — every start is a NEW session; recover.py
first repairs whatever the previous run/power cut left behind.

IMU + GPS + batch writing run even if the camera is missing; the camera is
(re)opened in the background. Any fatal error exits non-zero so systemd
restarts the whole thing. A systemd watchdog ping is sent from the main
loop, so a hung loop (CUDA/GStreamer stall) also gets restarted.

Env: P2_FPS (12), P2_CONF (0.40), P2_CAM_DEV, P2_GPS_DEV, P2_DATA ...
"""
import fcntl
import json
import os
import shutil
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import recover  # noqa: E402
from batch import BatchManager  # noqa: E402
from clock import Clock, mono_ns  # noqa: E402
from common import DATA  # noqa: E402
from fuse import Fusion, ImuRing  # noqa: E402
from gps import Gps  # noqa: E402
from imu import ImuThread  # noqa: E402
from track import Tracker  # noqa: E402

TARGET_FPS = float(os.environ.get("P2_FPS", "12"))
HEARTBEAT_S = 5.0
LOG_S = 30.0

STOP = False


def _sig(signum, frame):
    global STOP
    STOP = True


def sd_notify(msg):
    path = os.environ.get("NOTIFY_SOCKET")
    if not path:
        return
    if path.startswith("@"):
        path = "\0" + path[1:]
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.sendto(msg.encode(), path)
        s.close()
    except OSError:
        pass


def log(*a):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"),
                                  " ".join(str(x) for x in a)))
    sys.stdout.flush()


def write_status(st):
    p = os.path.join(DATA, "status.json")
    try:
        with open(p + ".tmp", "w") as f:
            f.write(json.dumps(st, indent=1, sort_keys=True))
        os.replace(p + ".tmp", p)
    except OSError:
        pass


def main():
    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    os.makedirs(DATA, exist_ok=True)
    lock = open(os.path.join(DATA, "pipe2.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another pipe2 instance is running — exiting")
        return 3

    log("recovery scan")
    try:
        recover.main()
    except Exception as e:      # never let recovery block logging
        log("recovery error (continuing):", repr(e))

    # Heavy imports/loads FIRST: TensorRT deserialization holds the GIL for
    # seconds, which would delay GPS/IMU timestamps if their threads ran.
    from yolo import Yolo
    from cam import Camera
    yolo = Yolo()

    clock = Clock()
    bm = BatchManager(clock)
    log("session", bm.sess_id)
    gps = Gps(clock, on_clock_change=bm.rotate)
    ring = ImuRing()

    def imu_cb(m, row):
        ring.push(m, row)
        bm.imu(m, row)

    imu = ImuThread(imu_cb)
    fusion = Fusion(gps, ring, bm.det)
    gps.start()
    imu.start()

    trk = Tracker()
    cam = None
    cam_err_logged = 0.0
    cam_open_t = 0.0
    seq = 0
    frames = infer = n_det = 0
    last_inf = 0.0
    min_dt = 1.0 / TARGET_FPS
    t_start = last_hb = last_log = time.monotonic()
    hb_frames = hb_infer = 0
    last_frame_mono = 0
    stalls = 0
    sd_notify("READY=1")
    log("running")
    rc = 0
    try:
        while not STOP:
            now = time.monotonic()
            if cam is None:
                try:
                    cam = Camera()
                    cam_open_t = time.monotonic()
                    log("camera opened")

                except Exception as e:
                    if now - cam_err_logged > 10:
                        log("camera not available:", e)
                        cam_err_logged = now
                    time.sleep(1.0)
                    fusion.poll()
                    sd_notify("WATCHDOG=1")
            else:
                fr, m, s2 = cam.read(seq, timeout=0.5)
                if fr is not None:
                    seq = s2
                    stalls = 0
                    frames += 1
                    hb_frames += 1
                    last_frame_mono = now
                    if now - last_inf >= min_dt:
                        last_inf = now
                        dets = yolo(fr)
                        infer += 1
                        hb_infer += 1
                        for tid, det in trk.step(dets, m / 1e9):
                            fusion.submit(tid, det, m)
                            n_det += 1
                elif now - max(last_frame_mono, cam_open_t) > 20:
                    # cam thread can itself be stuck inside cap.read():
                    # drop it and reopen in-process (no restart => no empty
                    # new session every minute while the camera is unplugged)
                    stalls += 1
                    log("camera produced no frames for 20 s -> reopen (%d)"
                        % stalls)
                    if stalls > 5:
                        raise RuntimeError("camera stalled %d times" % stalls)
                    cam.release()
                    cam = None
                    last_frame_mono = 0
            if not bm.alive():
                raise RuntimeError("batch writer died: %s" % bm.failed)
            fusion.poll()
            now = time.monotonic()
            if now - last_hb >= HEARTBEAT_S:
                dt = now - last_hb
                st = {"time_utc": clock.utc_s(mono_ns()),
                      "uptime_s": round(now - t_start, 1),
                      "session": bm.sess_id, "batch": bm.bid,
                      "camera": {"open": cam is not None,
                                 "fps": round(hb_frames / dt, 1),
                                 "frame_age_s": round(now - last_frame_mono, 1)
                                 if last_frame_mono else None,
                                 "reopens": cam.reopens if cam else 0},
                      "yolo_fps": round(hb_infer / dt, 1),
                      "detections": n_det, "rows_written": fusion.n_rows,
                      "rows_with_gps": fusion.n_gps,
                      "pending": len(fusion.pend),
                      "imu": {"rows": imu.n, "errors": imu.errors},
                      "gps": gps.status(), "clock": clock.snapshot(),
                      "writer_queue": bm.q.qsize(),
                      "dropped": bm.dropped, "writer_ok": bm.alive(),
                      "disk_free_mb": int(shutil.disk_usage(DATA).free
                                          / 1e6)}
                write_status(st)
                sd_notify("WATCHDOG=1")
                if clock.check_system():
                    log("system clock stepped (NTP) -> new batch")
                    bm.rotate()
                hb_frames = hb_infer = 0
                last_hb = now
                if now - last_log >= LOG_S:
                    g = st["gps"]
                    log("cam %.1ffps yolo %.1ffps det=%d rows=%d gps=%s "
                        "sats=%s imu=%d clk=%s" % (
                            st["camera"]["fps"], st["yolo_fps"], n_det,
                            fusion.n_rows, "FIX" if g["fix"] else "no-fix",
                            g["sats"], imu.n, st["clock"]["source"]))
                    last_log = now
    except Exception as e:
        log("FATAL:", repr(e))
        rc = 1
    finally:
        log("stopping")
        sd_notify("STOPPING=1")
        imu.stop()
        gps.stop()
        fusion.flush()
        try:
            bm.close()
        except Exception as e:
            log("close error:", e)
        if cam:
            cam.release()
        yolo.close()
    log("stopped rc=%d" % rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
