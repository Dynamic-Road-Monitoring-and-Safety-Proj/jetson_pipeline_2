#!/usr/bin/env python3
"""Live camera preview on the Jetson screen. Service must be STOPPED.

Usage: cam_preview.py [--detect]
  plain     : camera view + fps  (aim/focus the camera, check exposure)
  --detect  : also runs the pothole model and draws boxes (same settings as
              the pipeline: P2_CLASSES=pothole, P2_CONF=0.55) so you can see
              what it would log. Nothing is written to disk.
Keys: q or Esc = quit.   Works with P2_CAM=file P2_VIDEO=... as well.
"""
import os
import sys
import time

os.environ.setdefault("DISPLAY", ":0")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipe2"))
import cv2  # noqa: E402

detect = "--detect" in sys.argv
yolo = None
if detect:
    from yolo import Yolo    # load before the camera (TensorRT load is slow)
    yolo = Yolo()
from cam import Camera  # noqa: E402

cam = Camera()
seq, n, t0, fps = 0, 0, time.monotonic(), 0.0
last = []
try:
    while True:
        fr, m, s2 = cam.read(seq, timeout=1.0)
        if fr is None:
            if cam.eof:
                break
            continue
        seq = s2
        if yolo:
            last = yolo(fr)
        img = fr.copy()
        for d in last:
            x1, y1, x2, y2 = int(d[2]), int(d[3]), int(d[4]), int(d[5])
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 255), 3)
            cv2.putText(img, "%s %.2f" % (d[0], d[1]), (x1, max(20, y1 - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
        n += 1
        if time.monotonic() - t0 >= 1.0:
            fps, n, t0 = n / (time.monotonic() - t0), 0, time.monotonic()
        cv2.putText(img, "%.1f fps  %dx%d%s" % (fps, img.shape[1], img.shape[0],
                    "  detect ON" if detect else ""), (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
        cv2.imshow("Pipeline 2 preview (q = quit)", cv2.resize(img, (960, 540)))
        k = cv2.waitKey(1) & 0xFF
        if k in (27, ord("q")):
            break
finally:
    cam.release()
    cv2.destroyAllWindows()
