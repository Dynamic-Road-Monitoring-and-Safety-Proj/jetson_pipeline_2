#!/usr/bin/env python3
"""Phase 1 acceptance: camera -> YOLO -> tracker -> GPS-stub for N seconds.

Proves frames + boxes + track IDs + (empty) GPS flow with mono timestamps.
Usage: python3 acquire.py [seconds]
"""
import sys
import time

from cam import Camera
from gps import Gps
from track import Tracker
from yolo import Yolo

STEP_EVERY = 3  # ~10fps off a 30fps stream


def main(secs=20):
    cam, yolo, trk, gps = Camera(), Yolo(), Tracker(), Gps()
    n_frame = n_det = 0
    t_end = time.monotonic() + secs
    try:
        while time.monotonic() < t_end:
            fr, mono = cam.read()
            if fr is None:
                break
            if n_frame % STEP_EVERY == 0:
                sec = mono / 1e9
                dets = trk.step(yolo(fr), sec)
                n_det += len(dets)
                gps.sample()
            n_frame += 1
    finally:
        cam.release()
        yolo.close()
    fps = n_frame / max(secs, 1e-3)
    print("frames=%d stream_fps=%.1f detections=%d tracks=%d" %
          (n_frame, fps, n_det, trk.next_id - 1))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
