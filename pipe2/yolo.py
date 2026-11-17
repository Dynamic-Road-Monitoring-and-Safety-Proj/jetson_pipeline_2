#!/usr/bin/env python3
"""YOLO TensorRT inference. Model, input size and class ORDER come from
models/model.json (engine FP16 batch-1, built from the trained model's ONNX).
Confidence threshold 0.40 (P2_CONF). Reported classes: P2_CLASSES (default
garbage,pothole); other classes are ignored before argmax. Per-class NMS."""
import json
import os
import time

import cv2
import numpy as np

try:
    import tensorrt as trt
    HAS_TRT = True
except ImportError:
    HAS_TRT = False

CONF_TH = float(os.environ.get("P2_CONF", "0.40"))
IOU_TH = 0.45
MODELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "models")
# models/model.json: {"engine": "<file>", "classes": [names in TRAINING order],
#                     "imgsz": 640}. Swapping a model = new engine + edit this file.
CFG = json.load(open(os.environ.get("P2_MODEL_CFG") or
                     os.path.join(MODELS, "model.json")))
CLASSES = CFG["classes"]
# Only these classes are reported (comma list, env P2_CLASSES). Scores of
# all other classes are ignored BEFORE argmax, so they cannot steal a box.
KEEP = [i for i, c in enumerate(CLASSES)
        if c in [x.strip() for x in
                   os.environ.get("P2_CLASSES", "garbage,pothole").split(",")]]
ENGINE = (os.environ.get("P2_ENGINE") or os.path.join(MODELS, CFG["engine"]))
IMG = int(CFG.get("imgsz", 512))     # verified against the engine at load


class Yolo(object):
    def __init__(self, engine=ENGINE):
        TRT_LOGGER = trt.Logger(trt.Logger.WARNING)
        rt = trt.Runtime(TRT_LOGGER)
        with open(engine, "rb") as f:
            self.eng = rt.deserialize_cuda_engine(f.read())
        self.ctx = self.eng.create_execution_context()
        import pycuda.driver as cuda

        self.cuda = cuda
        cuda.init()
        self.dev = cuda.Device(0)
        self.cfx = self.dev.retain_primary_context()
        self.cfx.push()
        self.h_in = np.empty(
            tuple(self.eng.get_binding_shape(0)), np.float32)
        self.h_out = np.empty(
            tuple(self.eng.get_binding_shape(1)), np.float32)
        if self.h_in.shape[2:] != (IMG, IMG):
            raise RuntimeError("engine input %s != model.json imgsz %d" % (
                self.h_in.shape, IMG))
        if self.h_out.shape[1] != 4 + len(CLASSES):
            raise RuntimeError("engine output %s != 4+%d classes in model.json"
                               % (self.h_out.shape, len(CLASSES)))
        if not KEEP:
            raise RuntimeError("P2_CLASSES matches none of %s" % CLASSES)
        self.d_in = cuda.mem_alloc(self.h_in.nbytes)
        self.d_out = cuda.mem_alloc(self.h_out.nbytes)
        self.stream = cuda.Stream()

    def close(self):
        try:
            self.cfx.pop()
        except Exception:
            pass

    def __call__(self, frame):
        """frame: BGR. returns [(cls, conf, x1,y1,x2,y2)] in frame px."""
        h0, w0 = frame.shape[:2]
        s = min(IMG / w0, IMG / h0)
        nw, nh = int(w0 * s), int(h0 * s)
        dw, dh = (IMG - nw) // 2, (IMG - nh) // 2
        small = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((IMG, IMG, 3), 114, np.uint8)
        canvas[dh:dh + nh, dw:dw + nw] = small
        self.h_in[0] = canvas.transpose(2, 0, 1)[::-1] / 255.0
        self.cfx.push()
        self.cuda.memcpy_htod_async(self.d_in, self.h_in, self.stream)
        self.ctx.execute_async_v2(
            bindings=[int(self.d_in), int(self.d_out)],
            stream_handle=self.stream.handle)
        self.cuda.memcpy_dtoh_async(self.h_out, self.d_out, self.stream)
        self.stream.synchronize()
        self.cfx.pop()
        return self._nms(self.h_out[0], s, dw, dh, w0, h0)

    @staticmethod
    def _nms(pred, s, dw, dh, w0, h0):
        boxes = pred[:4].T
        scores = pred[4:].T[:, KEEP]
        sel = scores.argmax(1)
        cls = np.array(KEEP)[sel]
        conf = scores.max(1)
        keep = conf > CONF_TH
        boxes, cls, conf = boxes[keep], cls[keep], conf[keep]
        if len(boxes) == 0:
            return []
        x1 = np.clip((boxes[:, 0] - boxes[:, 2] / 2 - dw) / s, 0, w0)
        y1 = np.clip((boxes[:, 1] - boxes[:, 3] / 2 - dh) / s, 0, h0)
        x2 = np.clip((boxes[:, 0] + boxes[:, 2] / 2 - dw) / s, 0, w0)
        y2 = np.clip((boxes[:, 1] + boxes[:, 3] / 2 - dh) / s, 0, h0)
        order = conf.argsort()[::-1]
        # per-class NMS: offset boxes by class so classes never suppress each other
        off = cls.astype(np.float32) * 4096.0
        ox1, oy1, ox2, oy2 = x1 + off, y1 + off, x2 + off, y2 + off
        out = []
        while len(order):
            i = order[0]
            out.append((CLASSES[int(cls[i])], float(conf[i]),
                        float(x1[i]), float(y1[i]),
                        float(x2[i]), float(y2[i])))
            xx1 = np.maximum(ox1[i], ox1[order[1:]])
            yy1 = np.maximum(oy1[i], oy1[order[1:]])
            xx2 = np.minimum(ox2[i], ox2[order[1:]])
            yy2 = np.minimum(oy2[i], oy2[order[1:]])
            inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
            union = ((x2[i] - x1[i]) * (y2[i] - y1[i]) +
                     (x2[order[1:]] - x1[order[1:]]) *
                     (y2[order[1:]] - y1[order[1:]]) - inter)
            iou = inter / np.maximum(union, 1e-6)
            order = order[1:][iou < IOU_TH]
        return out


if __name__ == "__main__":
    import glob
    yolo = Yolo()
    # smoke test on any jpgs given as args
    n = 0
    t0 = time.monotonic()
    import sys
    for p in sys.argv[1:5]:
        for b in yolo(cv2.imread(p)):
            print(b[0], round(b[1], 2), "<-", p.split("/")[-1][:30])
            n += 1
    print("boxes=%d fps=%.1f" % (n, max(1, len(sys.argv[1:5])) / max(time.monotonic() - t0, 1e-3)))
    yolo.close()
