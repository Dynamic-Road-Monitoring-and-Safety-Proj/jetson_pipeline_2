#!/usr/bin/env python3
"""Phase 1: camera capture abstraction.

source: 'csi' (Pi IMX219 via nvarguscamerasrc, 1080p30) now;
        'usb' and 'both' later without changing callers.
read() -> (frame BGR, mono_ns). Zero-copy NVMM until final BGR handoff.
"""
import os
import time

import cv2

SRC = os.environ.get("P2_CAM", "csi")


class Camera(object):
    def __init__(self, source=SRC, width=1920, height=1080, fps=30):
        self.source = source
        if source == "csi":
            pipe = ("nvarguscamerasrc sensor-id=0 ! "
                    "video/x-raw(memory:NVMM),width=%d,height=%d,"
                    "framerate=%d/1 ! nvvidconv ! video/x-raw,format=BGRx ! "
                    "videoconvert ! video/x-raw,format=BGR ! appsink "
                    "drop=true max-buffers=2" % (width, height, fps))
        elif source == "usb":
            raise NotImplementedError("usb source lands with the USB cam")
        else:
            raise ValueError("unknown source: %s" % source)
        self.cap = cv2.VideoCapture(pipe, cv2.CAP_GSTREAMER)
        if not self.cap.isOpened():
            raise RuntimeError("camera open failed: %s" % source)

    def read(self):
        ok, frame = self.cap.read()
        return (frame if ok else None), int(time.monotonic() * 1e9)

    def release(self):
        self.cap.release()


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 150
    cam = Camera()
    got, t0 = 0, time.monotonic()
    mono0 = None
    while got < n:
        fr, mono = cam.read()
        if fr is None:
            break
        if mono0 is None:
            mono0 = mono
        got += 1
    dt = time.monotonic() - t0
    print("frames=%d fps=%.1f shape=%s mono_span_s=%.2f" %
          (got, got / max(dt, 1e-3), fr.shape if got else None,
           (mono - mono0) / 1e9 if got else 0.0))
    cam.release()
