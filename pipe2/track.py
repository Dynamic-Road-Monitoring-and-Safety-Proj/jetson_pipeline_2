#!/usr/bin/env python3
"""Phase 1: greedy IoU tracker — one ID per physical object across frames.

Same-frame cost ~0.1ms CPU. Server groups same-track rows into map events
later; Jetson only assigns IDs (spec: every valid observation retained).
"""
import numpy as np

TRACK_IOU = 0.30
TRACK_MAX_MISS = 1.0  # seconds unseen before a track closes


def _iou(ax1, ay1, ax2, ay2, bx1, by1, bx2, by2):
    inter = np.maximum(0, np.minimum(ax2, bx2) - np.maximum(ax1, bx1)) * \
        np.maximum(0, np.minimum(ay2, by2) - np.maximum(ay1, by1))
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / np.maximum(union, 1e-6)


class Tracker(object):
    def __init__(self):
        self.next_id = 1
        self.open = []    # [id, cls, x1,y1,x2,y2, first, last, maxconf, n]
        self.n_closed = 0     # closed tracks are not kept (no leak)

    def step(self, dets, sec):
        """dets: [(cls, conf, x1,y1,x2,y2)]. returns [(track_id, det)]."""
        out = []
        used = set()
        for d in sorted(dets, key=lambda x: -x[1]):
            best, bi = -1.0, -1
            for i, t in enumerate(self.open):
                if i in used or t[1] != d[0]:
                    continue
                v = _iou(d[2], d[3], d[4], d[5], t[2], t[3], t[4], t[5])
                if v > TRACK_IOU and v > best:
                    best, bi = v, i
            if bi >= 0:
                t = self.open[bi]
                used.add(bi)
                t[2:6] = [d[2], d[3], d[4], d[5]]
                t[7] = sec
                t[8] = max(t[8], d[1])
                t[9] += 1
                out.append((t[0], d))
            else:
                t = [self.next_id, d[0], d[2], d[3], d[4], d[5],
                     sec, sec, d[1], 1]
                self.next_id += 1
                self.open.append(t)
                out.append((t[0], d))
        keep = []
        for t in self.open:
            if sec - t[7] > TRACK_MAX_MISS:
                self.n_closed += 1
            else:
                keep.append(t)
        self.open = keep
        return out

    def finish(self):
        return self.open
