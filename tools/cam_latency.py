#!/usr/bin/env python3
"""Camera latency calibration (tap test). Pipeline/service must be STOPPED.

Put the IMU board IN VIEW of the camera (resting on a table/book) and tap the
table ~8 times, 2-3 s apart, while this runs. For every tap we compare the
IMU spike time (reference, ~instant) with the first frame showing motion.
latency = frame ARRIVAL time - IMU spike time  -> set P2_CAM_LAT_S to it.

Usage: cam_latency.py [SECS=25]
"""
import os
import sys
import time

os.environ["P2_CAM_LAT_S"] = "0"      # we want raw arrival times
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipe2"))
import numpy as np  # noqa: E402
import cv2  # noqa: E402
from cam import Camera  # noqa: E402
from imu import ImuThread  # noqa: E402

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 25
imu_s = []        # (mono_s, |a| in g)
frames = []       # (arrival_mono_s, motion energy)

imu = ImuThread(lambda m, r: imu_s.append(
    (m / 1e9, (r[0] ** 2 + r[1] ** 2 + r[2] ** 2) ** 0.5)))
cam = Camera()
imu.start()
print("TAP the table next to the IMU now (about 8 taps) for %d s ..." % secs)
prev, seq, t_end = None, 0, time.monotonic() + secs
while time.monotonic() < t_end:
    fr, m, s2 = cam.read(seq, timeout=0.5)
    if fr is None:
        continue
    seq = s2
    g = cv2.cvtColor(cv2.resize(fr, (160, 90)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    if prev is not None:
        frames.append((m / 1e9, float(np.abs(g - prev).mean())))
    prev = g
imu.stop()
cam.release()

if len(imu_s) < 100 or len(frames) < 50:
    print("FAIL: too little data imu=%d frames=%d" % (len(imu_s), len(frames)))
    sys.exit(1)

ia = np.array(imu_s)
base = np.median(ia[:, 1])
dev = np.abs(ia[:, 1] - base)
thr = max(0.08, 6 * np.median(dev))
taps, last = [], -9
for t, d in zip(ia[:, 0], dev):
    if d > thr and t - last > 1.2:
        taps.append(t)
        last = t
fa = np.array(frames)
fbase = np.median(fa[:, 1])
fthr = fbase + max(1.0, 5 * np.median(np.abs(fa[:, 1] - fbase)))
lats = []
for t in taps:
    sel = fa[(fa[:, 0] > t - 0.05) & (fa[:, 0] < t + 0.6)]
    hit = sel[sel[:, 1] > fthr]
    if len(hit):
        lats.append(hit[0, 0] - t)
print("taps detected by IMU: %d, matched in video: %d" % (len(taps), len(lats)))
if len(lats) < 4:
    print("FAIL: need >=4 matched taps. Make sure the IMU board is clearly in "
          "view and tap firmly, then re-run.")
    sys.exit(1)
lats = np.array(lats)
med = float(np.median(lats))
print("latencies (s): %s" % " ".join("%.3f" % x for x in sorted(lats)))
print("LAT=%.3f  (spread %.3f..%.3f, frame period ~%.3f)" % (
    med, lats.min(), lats.max(), 1.0 / max(1.0, len(fa) / secs)))
print("PASS" if lats.max() - lats.min() < 0.25 else "WARN: noisy, repeat")
