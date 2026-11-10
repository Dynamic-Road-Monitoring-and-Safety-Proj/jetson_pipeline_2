#!/usr/bin/env python3
"""Camera latency calibration (tap test). Pipeline/service must be STOPPED.

Put the IMU board IN VIEW of the camera (resting on a table/book) and tap the
table ~12-15 times, 2-3 s apart, while this runs. For every tap we compare the
IMU spike time (reference, ~instant) with the first frame showing motion.
latency = frame ARRIVAL time - IMU spike time  -> set P2_CAM_LAT_S to it.

Usage: cam_latency.py [SECS=40]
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

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 40
imu_s = []        # (mono_s, |a| in g)
frames = []       # (arrival_mono_s, motion energy)

imu = ImuThread(lambda m, r: imu_s.append(
    (m / 1e9, (r[0] ** 2 + r[1] ** 2 + r[2] ** 2) ** 0.5)))
cam = Camera()
imu.start()
print("TAP the table next to the IMU now (12-15 taps, firm, ~2.5 s apart) for %d s ..." % secs)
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
fa = np.array(frames)
fbase = np.median(fa[:, 1])
fnoise = np.median(np.abs(fa[:, 1] - fbase))
fthr = fbase + max(1.0, 5 * fnoise)
# tap onset = first sample reaching 25% of that tap's own peak (threshold-free)
taps, last = [], -9
for i, (t, d) in enumerate(zip(ia[:, 0], dev)):
    if d > thr and t - last > 1.2:
        last = t
        w = (ia[:, 0] >= t) & (ia[:, 0] < t + 0.15)
        peak = dev[w].max()
        pre = np.where((ia[:, 0] >= t - 0.1) & (ia[:, 0] <= t + 0.15) &
                       (dev > 0.25 * peak))[0]
        taps.append(ia[pre[0], 0])
lats = []
for t in taps:
    w = (fa[:, 0] > t - 0.15) & (fa[:, 0] < t + 0.6)
    sel = fa[w]
    if len(sel) == 0 or sel[:, 1].max() < fthr:
        continue
    lvl = fbase + 0.25 * (sel[:, 1].max() - fbase)
    hit = sel[(sel[:, 1] > lvl) & (sel[:, 0] > t - 0.15)]
    lats.append(hit[0, 0] - t)
print("taps detected by IMU: %d, matched in video: %d" % (len(taps), len(lats)))
if len(lats) < 6:
    print("FAIL: need >=6 matched taps (got %d). IMU board must be clearly in "
          "view and the tap firm; re-run." % len(lats))
    sys.exit(1)
lats = np.sort(np.array(lats))
k = max(1, len(lats) // 5)
core = lats[k:-k] if len(lats) > 2 * k + 2 else lats      # trim 20% each side
mean = float(core.mean())
sem = float(core.std() / np.sqrt(len(core)))
period = np.median(np.diff(fa[:, 0]))
print("latencies (s): %s" % " ".join("%.3f" % x for x in lats))
print("LAT=%.3f +- %.3f  (trimmed mean of %d of %d taps; frame period %.3f)" % (
    mean, sem, len(core), len(lats), period))
print("PASS" if sem < 0.02 else "WARN: still noisy (+-%.3f), do more taps" % sem)
