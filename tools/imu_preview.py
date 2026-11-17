#!/usr/bin/env python3
"""IMU preview / orientation capture. Safe to run while the service runs (register reads are atomic I2C transactions).

  imu_preview.py            live view (accel g, gyro dps, 5 lines/s), Ctrl+C stops
  imu_preview.py snap NAME  hold still ~3 s, print ONE averaged line labelled NAME
Use snap for each pose, then paste the lines:
  snap flat      (board in its final mounted position, car level)
  snap nose_up   (front of the CAR/board lifted ~45 deg, if you can)
  snap left_up   (left side lifted ~45 deg, if you can)
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipe2"))
from imu import MPU, ACCEL_SCALE, GYRO_SCALE  # noqa: E402


def sample(m):
    v = m.read()
    return v


m = MPU()
if len(sys.argv) > 1 and sys.argv[1] == "snap":
    name = sys.argv[2] if len(sys.argv) > 2 else "pose"
    acc = [0.0] * 6
    n = 0
    t_end = time.time() + 3
    while time.time() < t_end:
        v = sample(m)
        v = list(v)[-6:]
        for i in range(6):
            acc[i] += v[i]
        n += 1
        time.sleep(0.01)
    a = [x / n for x in acc]
    print("SNAP %-9s ax=%+.3f ay=%+.3f az=%+.3f g | gx=%+.2f gy=%+.2f gz=%+.2f dps (n=%d)" % (
        (name,) + tuple(a) + (n,)))
else:
    print("CAR frame: x=fwd y=left z=up (level+still => az ~ +1.0)   (Ctrl+C stops)")
    print("ax[g]    ay[g]    az[g]  | gx[dps] gy[dps] gz[dps]")
    try:
        while True:
            v = list(sample(m))[-6:]
            sys.stdout.write("\r%+7.3f  %+7.3f  %+7.3f | %+7.2f %+7.2f %+7.2f   " % tuple(v))
            sys.stdout.flush()
            time.sleep(0.2)
    except KeyboardInterrupt:
        print()
