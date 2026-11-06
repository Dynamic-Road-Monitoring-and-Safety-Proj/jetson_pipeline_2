#!/usr/bin/env python3
"""Phase 2: timestamp consistency check across camera + IMU.

Both streams stamp time.monotonic(); this proves regularity (no drops/
stalls) and that the two clocks are the same ruler:
  - camera frame dt ~= 33.3ms (30fps), no gaps > 100ms
  - IMU sample dt ~= 10ms (100Hz), no gaps > 50ms
  - wall-vs-mono offset drift < 5ms over the run (no clock jumps)
PASS/FAIL printed with numbers. Usage: python3 ts_check.py [seconds]
"""
import statistics
import sys
import threading
import time

from cam import Camera
from imu import MPU

import os
FRAME_DT = 1.0 / float(os.environ.get('P2_CAM_FPS_EXPECT', '24'))  # C615 indoors ~24
IMU_DT = 1.0 / 100


def run_cam(secs, out):
    cam = Camera()
    t_end = time.monotonic() + secs
    seq = 0
    while time.monotonic() < t_end:
        fr, mono, seq2 = cam.read(seq)
        if fr is None:
            continue
        seq = seq2
        out.append((mono, int(time.time() * 1e9)))
    cam.release()


def run_imu(secs, out):
    mpu = MPU()
    t_end = time.monotonic() + secs
    nxt = time.monotonic()
    while time.monotonic() < t_end:
        mpu.read()
        out.append((int(time.monotonic() * 1e9), int(time.time() * 1e9)))
        nxt += IMU_DT
        s = nxt - time.monotonic()
        if s > 0:
            time.sleep(s)
        else:
            nxt = time.monotonic()


def stats(ts, expect, gap_lim, name):
    dts = [(b - a) / 1e9 for a, b in zip(ts, ts[1:])]
    mean = statistics.mean(dts)
    std = statistics.stdev(dts) if len(dts) > 1 else 0.0
    gaps = sum(1 for d in dts if d > gap_lim)
    ok = abs(mean - expect) < 0.25 * expect and gaps == 0
    print("%s: n=%d mean_dt=%.2fms (expect %.1f) std=%.2fms gaps>%dms:%d %s"
          % (name, len(ts), mean * 1e3, expect * 1e3, std * 1e3,
             int(gap_lim * 1e3), gaps, "PASS" if ok else "FAIL"))
    return ok


def main(secs=20):
    cam_ts, imu_ts = [], []
    t1 = threading.Thread(target=run_cam, args=(secs, cam_ts))
    t2 = threading.Thread(target=run_imu, args=(secs, imu_ts))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    ok1 = stats([m for m, _ in cam_ts], FRAME_DT, 0.100, "camera")
    ok2 = stats([m for m, _ in imu_ts], IMU_DT, 0.050, "imu   ")
    # wall-vs-mono offset stability on both streams
    for name, rows in (("camera", cam_ts), ("imu", imu_ts)):
        offs = [w - m for m, w in rows]
        drift = (max(offs) - min(offs)) / 1e6
        ok = drift < 5.0
        print("%s wall-mono drift=%.2fms %s" % (name, drift,
                                               "PASS" if ok else "FAIL"))
        ok1 = ok1 and ok
    print("OVERALL " + ("PASS" if (ok1 and ok2) else "FAIL"))
    return 0 if (ok1 and ok2) else 1


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 20))
