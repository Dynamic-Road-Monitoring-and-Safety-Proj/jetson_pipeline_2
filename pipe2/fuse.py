#!/usr/bin/env python3
"""Phase 3: detection-to-IMU + detection-to-GPS fusion.

For each detection at mono time T (seconds):
  - nearest IMU sample (binary search, expect <= 5ms at 100Hz)
  - GPS: stub returns invalid -> empty lat/lon, gps_valid=0 (never fabricated)
Fused row: timestamp,track_id,class,confidence,x1,y1,x2,y2,
           latitude,longitude,gps_valid,accel_x,accel_y,accel_z,
           gyro_x,gyro_y,gyro_z
YOLO never waits: IMU ring is lock-free-ish (GIL append/pop), GPS is instant.
"""
import bisect
import collections
import csv
import threading
import time

from cam import Camera
from gps import Gps
from imu import MPU
from track import Tracker
from yolo import Yolo

IMU_RING_S = 5.0      # seconds of IMU kept for matching
STEP_EVERY = 3        # ~10fps off 30fps stream


class ImuRing(object):
    def __init__(self):
        self.ts = collections.deque()
        self.rows = collections.deque()
        self.lock = threading.Lock()

    def push(self, mono_ns, row):
        with self.lock:
            self.ts.append(mono_ns)
            self.rows.append(row)
            while self.ts and mono_ns - self.ts[0] > IMU_RING_S * 1e9:
                self.ts.popleft()
                self.rows.popleft()

    def nearest(self, mono_ns):
        with self.lock:
            if not self.ts:
                return None, None
            i = bisect.bisect_left(self.ts, mono_ns)
            cands = []
            if i < len(self.ts):
                cands.append(i)
            if i > 0:
                cands.append(i - 1)
            j = min(cands, key=lambda k: abs(self.ts[k] - mono_ns))
            return self.rows[j], abs(self.ts[j] - mono_ns)


class Fuse(object):
    def __init__(self):
        self.ring = ImuRing()
        self.gps = Gps()

    def fuse(self, track_id, det, mono_ns):
        """det: (cls, conf, x1,y1,x2,y2). returns fused row tuple + imu dt."""
        cls, conf, x1, y1, x2, y2 = det
        imu, dt = self.ring.nearest(mono_ns)
        if imu is None:
            imu = (0.0,) * 6
            dt = -1
        valid, lat, lon, _, _ = self.gps.sample()
        return ((mono_ns / 1e9, track_id, cls, round(conf, 3),
                 int(x1), int(y1), int(x2), int(y2),
                 lat if valid else "", lon if valid else "",
                 1 if valid else 0) + tuple(imu), dt)


def main(secs=25, out="/tmp/p3_detections.csv"):
    cam, yolo, trk, fuse = Camera(), Yolo(), Tracker(), Fuse()
    mpu = MPU()
    stop = threading.Event()

    def imu_loop():
        nxt = time.monotonic()
        while not stop.is_set():
            mono_ns = int(time.monotonic() * 1e9)
            fuse.ring.push(mono_ns, mpu.read())
            nxt += 0.01
            s = nxt - time.monotonic()
            if s > 0:
                time.sleep(s)
            else:
                nxt = time.monotonic()

    t = threading.Thread(target=imu_loop)
    t.start()
    n_det, dts = 0, []
    try:
        with open(out, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["timestamp", "track_id", "class", "confidence",
                        "x1", "y1", "x2", "y2", "latitude", "longitude",
                        "gps_valid", "accel_x", "accel_y", "accel_z",
                        "gyro_x", "gyro_y", "gyro_z"])
            t_end = time.monotonic() + secs
            n_frame = 0
            while time.monotonic() < t_end:
                fr, mono = cam.read()
                if fr is None:
                    break
                if n_frame % STEP_EVERY == 0:
                    for tid, det in trk.step(yolo(fr), mono / 1e9):
                        row, dt = fuse.fuse(tid, det, mono)
                        w.writerow([round(row[0], 3)] + list(row[1:]))
                        n_det += 1
                        if dt >= 0:
                            dts.append(dt)
                n_frame += 1
    finally:
        stop.set()
        t.join()
        cam.release()
        yolo.close()
    import statistics
    ms = (statistics.mean(dts) / 1e6) if dts else -1
    print("detections=%d mean_imu_match=%.2fms (expect <=5) %s" %
          (n_det, ms, "PASS" if 0 <= ms <= 5 else
           ("EMPTY (no boxes indoors?)" if n_det == 0 else "FAIL")))
    print("rows -> %s" % out)


if __name__ == "__main__":
    import sys
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 25)
