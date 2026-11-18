#!/usr/bin/env python3
"""Fusion: detection + GPS (interpolated) + nearest IMU -> one CSV row.

All streams are matched on the shared mono clock (see clock.py).
Each detection waits briefly in a bounded pending queue until the GPS has
reported an epoch AFTER the detection time (so the position can be
interpolated between two fixes), or PEND_S passes (-> gps_valid=0, empty
lat/lon). YOLO never waits: submit() is O(1) and resolution happens in poll().

Row tail (after timestamp, which BatchManager adds):
 track_id,class,confidence,x1,y1,x2,y2,latitude,longitude,gps_valid,
 speed_mps,accel_x..z,gyro_x..z
IMU fields are blank (not zero!) if no IMU sample within IMU_MAX_DT.
"""
import bisect
import collections
import threading

from clock import mono_ns

IMU_RING_S = 8.0
IMU_MAX_DT_NS = 50 * 10 ** 6
PEND_S = 2.5
PEND_MAX = 400


class ImuRing(object):
    def __init__(self):
        self.ts = []
        self.rows = []
        self.lock = threading.Lock()

    def push(self, m, row):
        with self.lock:
            self.ts.append(m)
            self.rows.append(row)
            if len(self.ts) > IMU_RING_S * 130:
                cut = len(self.ts) - int(IMU_RING_S * 110)
                del self.ts[:cut]
                del self.rows[:cut]

    def nearest(self, m):
        with self.lock:
            if not self.ts:
                return None, None
            i = bisect.bisect_left(self.ts, m)
            c = [k for k in (i - 1, i) if 0 <= k < len(self.ts)]
            j = min(c, key=lambda k: abs(self.ts[k] - m))
            return self.rows[j], abs(self.ts[j] - m)


class Fusion(object):
    def __init__(self, gps, ring, sink):
        """sink(mono_ns, tail_list, jpg_bytes_or_None) receives finished rows in time order."""
        self.gps = gps
        self.ring = ring
        self.sink = sink
        self.pend = collections.deque()
        self.n_rows = self.n_gps = self.n_imu_missing = 0

    def submit(self, track_id, det, m, jpg=None):
        if len(self.pend) >= PEND_MAX:
            self._resolve(self.pend.popleft())
        self.pend.append((m, track_id, det, jpg))

    def poll(self, now=None):
        now = now or mono_ns()
        while self.pend:
            m = self.pend[0][0]
            decided = self.gps.last_epoch_mono > m
            if decided or now - m >= PEND_S * 1e9:
                self._resolve(self.pend.popleft())
            else:
                break

    def flush(self):
        while self.pend:
            self._resolve(self.pend.popleft())

    def _resolve(self, item):
        m, tid, det, jpg = item
        cls, conf, x1, y1, x2, y2 = det
        valid, lat, lon, spd = self.gps.at(m)
        imu, dt = self.ring.nearest(m)
        if imu is None or dt > IMU_MAX_DT_NS:
            imu_f = [""] * 6
            self.n_imu_missing += 1
        else:
            imu_f = ["%.4f" % imu[0], "%.4f" % imu[1], "%.4f" % imu[2],
                     "%.2f" % imu[3], "%.2f" % imu[4], "%.2f" % imu[5]]
        if valid:
            self.n_gps += 1
        tail = [tid, cls, "%.3f" % conf, int(x1), int(y1), int(x2),
                int(y2),
                "%.7f" % lat if valid else "",
                "%.7f" % lon if valid else "",
                1 if valid else 0,
                "%.2f" % spd if valid else ""] + imu_f
        self.n_rows += 1
        self.sink(m, tail, jpg)


def selftest():
    """Synthetic check: interpolation, pending, void GPS, missing IMU."""
    import clock as C
    out = []

    class FakeGps(object):
        last_epoch_mono = 0

        def __init__(s):
            s.fx = [(1000, 10.0, 20.0, 5.0), (2000, 10.001, 20.001, 7.0)]

        def at(s, m):
            for a, b in zip(s.fx, s.fx[1:]):
                if a[0] <= m <= b[0]:
                    w = (m - a[0]) / float(b[0] - a[0])
                    return (True, a[1] + (b[1] - a[1]) * w,
                            a[2] + (b[2] - a[2]) * w,
                            a[3] + (b[3] - a[3]) * w)
            return False, None, None, None

    g, ring = FakeGps(), ImuRing()
    for k in range(0, 3000, 10):
        ring.push(k, (0.0, 0.0, 1.0, 0.0, 0.0, 0.0))
    f = Fusion(g, ring, lambda m, t, j=None: out.append((m, t)))
    f.submit(1, ("pothole", 0.9, 1, 2, 3, 4), 1500)   # bracketed
    f.submit(2, ("crack", 0.8, 1, 2, 3, 4), 5 * 10 ** 9)  # no GPS, no IMU
    f.poll(now=1600)
    assert not out, "must wait for GPS epoch"
    g.last_epoch_mono = 2000
    f.poll(now=1700)
    assert len(out) == 1 and out[0][1][9] == 1, out
    assert out[0][1][7] == "10.0005000" and out[0][1][10] == "6.00", out
    f.poll(now=5 * 10 ** 9 + int(PEND_S * 1e9) + 1)
    assert len(out) == 2 and out[1][1][9] == 0 and out[1][1][7] == ""
    assert out[1][1][11] == "", "missing IMU must be blank"
    print("fuse selftest PASS")


if __name__ == "__main__":
    selftest()
