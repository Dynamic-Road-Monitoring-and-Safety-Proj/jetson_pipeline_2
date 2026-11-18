#!/usr/bin/env python3
"""Camera capture: USB UVC (MJPG) now, reader thread, always-fresh frames.

A thread reads the camera continuously and keeps only the NEWEST frame with
its mono timestamp (stamped the moment the frame arrives). The YOLO loop
takes the latest frame, so inference lag never makes the timestamp stale.
Auto-reopens if the USB cam disappears.
Env: P2_CAM_LAT_S (0.068, tap-test calibrated), P2_CAM (usb|csi, default usb), P2_CAM_DEV (default /dev/video0),
     P2_CAM_W/H/FPS (default 1280x720@30).
     TEST WITHOUT CAMERA: P2_CAM=file P2_VIDEO=/path/video.mp4 [P2_VIDEO_LOOP=1]
     (played back in real time; at the end the pipeline stops cleanly).
"""
import os
import sys
import threading
import time

import cv2

from clock import mono_ns

SRC = os.environ.get("P2_CAM", "usb")
DEV = os.environ.get("P2_CAM_DEV", "/dev/video0")
W = int(os.environ.get("P2_CAM_W", "1280"))
H = int(os.environ.get("P2_CAM_H", "720"))
FPS = int(os.environ.get("P2_CAM_FPS", "30"))
VIDEO = os.environ.get("P2_VIDEO", "")
VIDEO_LOOP = os.environ.get("P2_VIDEO_LOOP", "0") == "1"
# Capture->arrival delay (exposure + USB + MJPG decode). tap-test calibrated 2026-11-10 (0.068 +-0.006);
# frame time = arrival - this.
CAM_LAT_NS = int(float(os.environ.get("P2_CAM_LAT_S", "0.068")) * 1e9)


def pipeline(source=SRC, dev=DEV, w=W, h=H, fps=FPS):
    if source == "usb":
        return ("v4l2src device=%s ! image/jpeg,width=%d,height=%d,"
                "framerate=%d/1 ! jpegdec ! videoconvert ! "
                "video/x-raw,format=BGR ! appsink drop=true max-buffers=1 "
                "sync=false" % (dev, w, h, fps))
    if source == "csi":
        return ("nvarguscamerasrc sensor-id=0 ! video/x-raw(memory:NVMM),"
                "width=%d,height=%d,framerate=%d/1 ! nvvidconv ! "
                "video/x-raw,format=BGRx ! videoconvert ! "
                "video/x-raw,format=BGR ! appsink drop=true max-buffers=1"
                % (w, h, fps))
    raise ValueError("unknown source: %s" % source)


class Camera(object):
    def __init__(self, source=SRC, start=True):
        self.source = source
        self.cap = None
        self.cond = threading.Condition()
        self.frame = None
        self.mono = 0
        self.seq = 0
        self.n = 0
        self.reopens = 0
        self.eof = False          # file source: video finished
        self.vfps = 30.0
        self.stop_ev = threading.Event()
        self.th = None
        self._open()          # fail fast at startup if camera is missing
        if start:
            self.start()

    def _open(self):
        if self.source == "file":
            if not VIDEO or not os.path.exists(VIDEO):
                raise RuntimeError("P2_VIDEO not found: %r" % VIDEO)
            cap = cv2.VideoCapture(VIDEO)
            self.vfps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            if self.vfps < 1 or self.vfps > 240:
                self.vfps = 30.0
        else:
            cap = cv2.VideoCapture(pipeline(self.source), cv2.CAP_GSTREAMER)
        if not cap.isOpened():
            raise RuntimeError("camera open failed: %s" % self.source)
        self.cap = cap

    def start(self):
        self.th = threading.Thread(target=self._run, name="cam")
        self.th.daemon = True
        self.th.start()

    def _run(self):
        bad = 0
        while not self.stop_ev.is_set():
            if self.cap is None:
                try:
                    self._open()
                    self.reopens += 1
                    bad = 0
                except RuntimeError:
                    self.stop_ev.wait(2.0)
                    continue
            t_read = time.monotonic()
            ok, fr = self.cap.read()
            m = mono_ns() - (0 if self.source == "file" else CAM_LAT_NS)
            if self.source == "file":
                if not ok or fr is None:
                    if VIDEO_LOOP:
                        self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    self.eof = True
                    return
                # play in real time (decode is faster than the video's fps)
                left = 1.0 / self.vfps - (time.monotonic() - t_read)
                if left > 0:
                    time.sleep(left)
                m = mono_ns()
            elif not ok or fr is None:
                bad += 1
                if bad > 30:
                    sys.stderr.write("camera lost, reopening\n")
                    self.cap.release()
                    self.cap = None
                else:
                    time.sleep(0.02)
                continue
            bad = 0
            with self.cond:
                self.frame, self.mono = fr, m
                self.seq += 1
                self.n += 1
                self.cond.notify_all()

    def read(self, last_seq=0, timeout=1.0):
        """Block for a frame newer than last_seq.
        returns (frame|None, mono_ns, seq)."""
        with self.cond:
            if self.seq == last_seq:
                self.cond.wait(timeout)
            if self.seq == last_seq:
                return None, self.mono, last_seq
            return self.frame, self.mono, self.seq

    def release(self):
        self.stop_ev.set()
        if self.th:
            self.th.join(2)
        # never release the capture while the reader thread may still be
        # blocked inside cap.read() (can hang/crash): leak it instead
        if self.cap is not None and not (self.th and self.th.is_alive()):
            self.cap.release()


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 5
    cam = Camera()
    t0 = time.monotonic()
    seq, got, shape, ts = 0, 0, None, []
    while time.monotonic() - t0 < secs:
        fr, m, seq2 = cam.read(seq)
        if fr is not None:
            seq = seq2
            got += 1
            shape = fr.shape
            ts.append(m)
    dts = [(b - a) / 1e6 for a, b in zip(ts, ts[1:])]
    print("frames=%d fps=%.1f shape=%s max_gap_ms=%.0f" %
          (got, got / secs, shape, max(dts) if dts else -1))
    cam.release()
