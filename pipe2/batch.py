#!/usr/bin/env python3
"""Phase 4: sessions + immutable batches for server upload.

sessions/session_<ts>/batch_<n>/detections.csv + imu.csv + batch_metadata.json
Rotation: 5 min OR 20 MB (env P4_ROTATE_S / P4_ROTATE_B for tests).
States: OPEN -> READY_TO_UPLOAD (+UPLOADING/UPLOADED/PENDING/RECOVERABLE later).
fsync on finalize; session state in session.json (ACTIVE/COMPLETE).
"""
import json
import os
import time

DATA = os.environ.get("P2_DATA",
                       "/home/sadakvision/ILGC/jetson_pipeline_2/data")
ROTATE_S = int(os.environ.get("P4_ROTATE_S", "300"))
ROTATE_B = int(os.environ.get("P4_ROTATE_B", str(20 << 20)))

DET_HDR = ["timestamp", "track_id", "class", "confidence", "x1", "y1",
           "x2", "y2", "latitude", "longitude", "gps_valid", "accel_x",
           "accel_y", "accel_z", "gyro_x", "gyro_y", "gyro_z"]
IMU_HDR = ["timestamp", "accel_x", "accel_y", "accel_z",
           "gyro_x", "gyro_y", "gyro_z"]


class BatchManager(object):
    def __init__(self, root=DATA):
        self.sess_id = "session_" + time.strftime("%Y%m%d_%H%M%S")
        self.sess = os.path.join(root, "sessions", self.sess_id)
        os.makedirs(self.sess, exist_ok=True)
        self._session_state("ACTIVE")
        self.n = 0
        self.det_f = self.imu_f = None
        self.meta = None
        self._open()

    def _session_state(self, state):
        with open(os.path.join(self.sess, "session.json"), "w") as f:
            f.write(json.dumps({"session_id": self.sess_id,
                                "state": state}) + "\n")

    def _open(self):
        self.n += 1
        self.bid = "batch_%06d" % self.n
        self.bdir = os.path.join(self.sess, self.bid)
        os.makedirs(self.bdir, exist_ok=True)
        self.det_f = open(os.path.join(self.bdir, "detections.csv"), "w",
                          buffering=1)
        self.imu_f = open(os.path.join(self.bdir, "imu.csv"), "w",
                          buffering=1)
        self.det_f.write(",".join(DET_HDR) + "\n")
        self.imu_f.write(",".join(IMU_HDR) + "\n")
        self.t0 = time.monotonic()
        self._meta("OPEN")

    def _meta(self, status):
        self.meta = {"session_id": self.sess_id, "batch_id": self.bid,
                     "start_mono": self.t0,
                     "end_mono": time.monotonic(), "status": status,
                     "det_rows": getattr(self, "_nd", 0),
                     "imu_rows": getattr(self, "_ni", 0)}
        with open(os.path.join(self.bdir, "batch_metadata.json"), "w") as f:
            f.write(json.dumps(self.meta, indent=1))

    def _size(self):
        s = 0
        for p in ("detections.csv", "imu.csv"):
            try:
                s += os.path.getsize(os.path.join(self.bdir, p))
            except OSError:
                pass
        return s

    def _rotate_check(self):
        if (time.monotonic() - self.t0 >= ROTATE_S or
                self._size() >= ROTATE_B):
            self.close_batch()
            self._nd = self._ni = 0
            self._open()

    def det(self, row):
        self.det_f.write(",".join(str(x) for x in row) + "\n")
        self._nd = getattr(self, "_nd", 0) + 1
        self._rotate_check()

    def imu(self, row):
        self.imu_f.write(",".join(str(x) for x in row) + "\n")
        self._ni = getattr(self, "_ni", 0) + 1
        if self._ni % 200 == 0:
            self._rotate_check()

    def close_batch(self):
        self.det_f.flush()
        self.imu_f.flush()
        os.fsync(self.det_f.fileno())
        os.fsync(self.imu_f.fileno())
        self.det_f.close()
        self.imu_f.close()
        self._meta("READY_TO_UPLOAD")

    def close(self):
        try:
            self.close_batch()
        except ValueError:
            pass
        self._session_state("COMPLETE")
        return self.sess


if __name__ == "__main__":
    import sys
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 70
    bm = BatchManager()
    t_end = time.monotonic() + secs
    nd = ni = 0
    try:
        while time.monotonic() < t_end:
            bm.det([round(time.monotonic(), 3), 1, "pothole", 0.9, 1, 2,
                    3, 4, "", "", 0, 0.1, 0.2, 9.8, 0.0, 0.0, 0.0])
            nd += 1
            for _ in range(8):
                bm.imu([round(time.monotonic(), 3), 0.1, 0.2, 9.8,
                        0.0, 0.0, 0.0])
                ni += 1
            time.sleep(0.08)
    finally:
        s = bm.close()
    import glob
    print("session:", s)
    print("batches:", sorted(
        os.path.basename(p) for p in glob.glob(os.path.join(s, "batch_*"))))
    print("det_rows=%d imu_rows=%d" % (nd, ni))
