#!/usr/bin/env python3
"""Find which IMU axis points to the car's FRONT. Run with the board in its
final mounting orientation (it may be held by hand in that orientation).

For ~10 s: slide the board QUICKLY ~15-20 cm toward the FRONT (the direction
you call front), pause 1 s, bring it back SLOWLY, pause, repeat (about 4x).
Keep the board's orientation unchanged (just slide, don't rotate).
Prints which axis and sign is forward (and which one is up from gravity).
Safe to run while the service runs (register reads are atomic I2C transactions)."""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipe2"))
from imu import MPU  # noqa: E402

m = MPU()
secs = 10
print("Slide the board FAST toward the car FRONT, return SLOWLY, ~4 times, for %d s ..." % secs)
rows = []
t_end = time.time() + secs
while time.time() < t_end:
    rows.append(list(m.read(raw=True))[:3])
    time.sleep(0.01)
n = len(rows)
mean = [sum(r[i] for r in rows) / n for i in range(3)]
g_axis = max(range(3), key=lambda i: abs(mean[i]))
names = "XYZ"
print("gravity: %s%s (%+.2f g) -> that axis is UP/DOWN" % (
    "+" if mean[g_axis] > 0 else "-", names[g_axis], mean[g_axis]))
dyn = [[r[i] - mean[i] for i in range(3)] for r in rows]
# smooth (5 samples) then look at the peaks of the two horizontal axes
def sm(v):
    return [sum(v[max(0, j - 2):j + 3]) / len(v[max(0, j - 2):j + 3]) for j in range(len(v))]
best = None
for i in range(3):
    if i == g_axis:
        continue
    s = sm([d[i] for d in dyn])
    pos, neg = max(s), -min(s)
    energy = pos if pos > neg else neg
    print("axis %s: peak +%.3f g / -%.3f g" % (names[i], pos, neg))
    if best is None or energy > best[1]:
        best = (i, energy, pos, neg)
i, e, pos, neg = best
if e < 0.08:
    print("FAIL: movement too weak (peak %.3f g). Slide faster/harder and retry." % e)
    sys.exit(1)
# fast stroke = bigger peak: forward sign = sign of the larger peak
sign = "+" if pos > neg else "-"
conf = max(pos, neg) / max(1e-6, min(pos, neg))
print("FORWARD = %s%s  (peak ratio %.1f; need >1.5 for a clear answer)" % (sign, names[i], conf))
print("PASS" if conf > 1.5 else "WARN: fast/slow strokes not distinct, repeat with a faster forward slide")
