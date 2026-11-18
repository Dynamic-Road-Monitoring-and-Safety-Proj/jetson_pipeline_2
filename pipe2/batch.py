#!/usr/bin/env python3
"""Sessions + immutable batches for server upload — single-writer design.

sessions/session_<ts>/batch_<n>/detections.csv + imu.csv + batch_metadata.json

* All producers (IMU thread, detection loop, GPS clock callback) only put
  items on a queue; ONE writer thread touches the files, so rotation can
  never race with a write.
* Rotation: ROTATE_S (5 min) OR ROTATE_B (20 MB), or forced when the clock
  state changes (GPS confirmed/stepped UTC) so each batch has exactly one
  mono->UTC offset (stored in its metadata).
* Durability: flush every 1 s, fsync + metadata refresh every 2 s, fsync on
  finalize. Metadata is written atomically (tmp + rename). A power cut loses
  at most ~2 s of written data (+ up to 2.5 s of detections still waiting
  for GPS); recover.py repairs the torn tail on next boot.
* Timestamps in the CSVs are UTC epoch seconds (ms resolution) computed from
  the batch's offset: ts = (mono_ns + offset_ns) / 1e9.
States: OPEN -> READY_TO_UPLOAD (-> UPLOADING/UPLOADED/PENDING),
        RECOVERABLE (set by recover.py for batches torn by power loss).
"""
import glob
import hashlib
import os
import queue
import threading
import time

from clock import Clock, mono_ns
from common import (DATA, DET_HDR, IMU_HDR, atomic_json, fsync_dir,
                    read_json)

ROTATE_S = int(os.environ.get("P4_ROTATE_S", "300"))
ROTATE_B = int(os.environ.get("P4_ROTATE_B", str(20 << 20)))
FLUSH_S = 1.0
FSYNC_S = 2.0


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class BatchManager(object):
    def __init__(self, clock=None, root=DATA):
        self.clock = clock or Clock()
        ts = time.strftime("%Y%m%d_%H%M%S",
                           time.gmtime(self.clock.utc_s(mono_ns())))
        base = os.path.join(root, "sessions")
        os.makedirs(base, exist_ok=True)
        sid, k = "session_" + ts, 1
        while os.path.exists(os.path.join(base, sid)):
            k += 1
            sid = "session_%s_%d" % (ts, k)
        self.sess_id = sid
        self.sess = os.path.join(base, sid)
        os.makedirs(self.sess)
        try:
            with open("/proc/sys/kernel/random/boot_id") as f:
                self.boot_id = f.read().strip()
        except OSError:
            self.boot_id = ""
        self.started_mono = mono_ns()
        self._session_state("ACTIVE")
        self.q = queue.Queue(maxsize=60000)
        self.dropped = 0
        self.n = 0
        self.nd = self.ni = 0
        self.nimg = self.img_bytes = self.img_failed = 0
        self.tot_det = self.tot_imu = 0
        self.det_f = self.imu_f = None
        self.stop_ev = threading.Event()
        self._open()
        self.failed = None
        self.th = threading.Thread(target=self._writer_guard, name="writer")
        self.th.daemon = True
        self.th.start()

    # ---- producer API (thread-safe) --------------------------------
    def det(self, mono, tail, jpg=None):
        """tail: the 17 non-timestamp, non-image detection columns.
        jpg: encoded JPEG bytes of the frame (or None). The writer saves it
        in THIS row's batch (img/f<mono_ms>.jpg, shared by all rows of one
        frame) and fills the 'image' column only if the file really landed."""
        self._put(("d", mono, tail, jpg))

    def imu(self, mono, vals):
        self._put(("i", mono, vals, None))

    def rotate(self):
        """Force a new batch (clock state changed)."""
        try:
            self.q.put(("r", 0, None, None), timeout=1.0)
        except queue.Full:
            self.dropped += 1

    def _put(self, item):
        try:
            self.q.put_nowait(item)
        except queue.Full:
            self.dropped += 1

    def alive(self):
        return self.th.is_alive() and not self.failed

    def close(self):
        try:
            self.q.put(("s", 0, None, None), timeout=2.0)
        except queue.Full:
            pass
        self.th.join(10)
        self._session_state("COMPLETE")
        return self.sess

    # ---- session / metadata ----------------------------------------
    def _session_state(self, state):
        atomic_json(os.path.join(self.sess, "session.json"), {
            "session_id": self.sess_id, "state": state,
            "boot_id": self.boot_id,
            "started_mono_ns": self.started_mono,
            "clock": self.clock.snapshot(),
            "clock_events": self.clock.events})

    def _meta(self, status, extra=None):
        snap = self.off
        m = {"session_id": self.sess_id, "batch_id": self.bid,
             "status": status,
             "start_utc": self.t0_utc, "end_utc": self.clock.utc_s(
                 mono_ns()) if status != "OPEN" else None,
             "start_mono_ns": self.t0_mono,
             "mono_to_utc_offset_ns": snap["offset_ns"],
             "utc_synced": snap["utc_synced"],
             "clock_source": snap["source"],
             "det_rows": self.nd, "imu_rows": self.ni,
             "images": self.nimg, "image_bytes": self.img_bytes,
             "imu_frame": "car: x=forward y=left z=up (accel g, gyro dps)",
             "schema": {"detections": DET_HDR, "imu": IMU_HDR}}
        if extra:
            m.update(extra)
        atomic_json(os.path.join(self.bdir, "batch_metadata.json"), m)

    # ---- batch files (writer thread only) --------------------------
    def _open(self):
        self.n += 1
        self.bid = "batch_%06d" % self.n
        self.bdir = os.path.join(self.sess, self.bid)
        os.makedirs(self.bdir, exist_ok=True)
        self.det_f = open(os.path.join(self.bdir, "detections.csv"), "w")
        self.imu_f = open(os.path.join(self.bdir, "imu.csv"), "w")
        self.det_f.write(",".join(DET_HDR) + "\n")
        self.imu_f.write(",".join(IMU_HDR) + "\n")
        self.det_f.flush()
        self.imu_f.flush()
        self.off = self.clock.snapshot()
        self.t0_mono = mono_ns()
        self.t0_utc = self.clock.utc_s(self.t0_mono)
        self.t0 = time.monotonic()
        self.nd = self.ni = 0
        self.nimg = self.img_bytes = 0
        self._last_flush = self._last_sync = time.monotonic()
        self._meta("OPEN")
        fsync_dir(self.sess)

    def _close_batch(self):
        for f in (self.det_f, self.imu_f):
            f.flush()
            os.fsync(f.fileno())
            f.close()
        sums = {n: _sha(os.path.join(self.bdir, n))
                for n in ("detections.csv", "imu.csv")}
        sizes = {n: os.path.getsize(os.path.join(self.bdir, n))
                 for n in ("detections.csv", "imu.csv")}
        self.tot_det += self.nd
        self.tot_imu += self.ni
        self._meta("READY_TO_UPLOAD", {"sha256": sums, "bytes": sizes})

    def _size(self):
        try:
            return self.det_f.tell() + self.imu_f.tell()
        except (ValueError, OSError):
            return 0

    def _shift_csv(self, path, delta_s):
        """Rewrite timestamp column (col 0) of path by +delta_s, atomically,
        always from the pristine .orig copy (idempotent if interrupted)."""
        orig = path + ".orig"
        if not os.path.exists(orig):
            with open(path, "rb") as f, open(orig + ".tmp", "wb") as o:
                o.write(f.read())
                o.flush()
                os.fsync(o.fileno())
            os.replace(orig + ".tmp", orig)
        tmp = path + ".tmp"
        with open(orig) as f, open(tmp, "w") as o:
            o.write(f.readline())
            for ln in f:
                ts, _, rest = ln.partition(",")
                o.write("%.3f,%s" % (float(ts) + delta_s, rest))
            o.flush()
            os.fsync(o.fileno())
        os.replace(tmp, path)

    def _correct_old(self):
        """Earlier batches of this session were stamped with a clock that
        was later found wrong (no RTC battery: boot clock can be hours off).
        Shift them to the now-known offset. Originals are kept as *.orig."""
        new = self.clock.snapshot()
        for d in sorted(glob.glob(os.path.join(self.sess, "batch_*"))):
            mp = os.path.join(d, "batch_metadata.json")
            m = read_json(mp)
            if (not m or m.get("status") != "READY_TO_UPLOAD" or
                    m.get("utc_synced")):
                continue
            cc = m.get("clock_correction") or {}
            # .orig files hold the ORIGINAL timestamps: always correct
            # relative to the original offset, never the already-corrected one
            base = cc.get("orig_offset_ns", m["mono_to_utc_offset_ns"])
            delta = new["offset_ns"] - base
            if abs(new["offset_ns"] - m["mono_to_utc_offset_ns"]) < 5 * 10 ** 6:
                continue
            for n in ("detections.csv", "imu.csv"):
                self._shift_csv(os.path.join(d, n), delta / 1e9)
            m["clock_correction"] = {
                "delta_ns": delta, "orig_offset_ns": base,
                "orig_files": ["detections.csv.orig", "imu.csv.orig"]}
            m["mono_to_utc_offset_ns"] = new["offset_ns"]
            m["utc_synced"] = bool(new["utc_synced"])
            m["clock_source"] = new["source"] + "-corrected"
            for k in ("start_utc", "end_utc"):
                if m.get(k) is not None:
                    m[k] = m[k] + delta / 1e9
            m["sha256"] = {n: _sha(os.path.join(d, n))
                           for n in ("detections.csv", "imu.csv")}
            atomic_json(mp, m)

    def _save_img(self, mono, jpg):
        """Atomic JPEG write into this batch's img/. Returns the relative
        path for the CSV, or "" on failure (the row is still written)."""
        name = "f%d.jpg" % (mono // 1000000)
        rel = "img/" + name
        d = os.path.join(self.bdir, "img")
        path = os.path.join(d, name)
        try:
            if os.path.exists(path):        # same frame, earlier row
                return rel
            os.makedirs(d, exist_ok=True)
            with open(path + ".tmp", "wb") as f:
                f.write(jpg)
                f.flush()
                os.fsync(f.fileno())
            os.replace(path + ".tmp", path)
            self.nimg += 1
            self.img_bytes += len(jpg)
            return rel
        except OSError:
            self.img_failed += 1
            return ""

    def _write_det(self, mono, tail, jpg):
        ts = (mono + self.off["offset_ns"]) / 1e9
        rel = self._save_img(mono, jpg) if jpg else ""
        self.det_f.write("%.3f,%s,%s\n" % (
            ts, ",".join(str(x) for x in tail), rel))
        self.nd += 1

    def _writer_guard(self):
        # A dead writer must be LOUD: main loop checks alive() and exits
        # non-zero so systemd restarts + recover.py repairs the batch.
        try:
            self._writer()
        except BaseException as e:
            self.failed = repr(e)
            import sys
            sys.stderr.write("WRITER DIED: %s\n" % self.failed)

    def _writer(self):
        while True:
            try:
                kind, mono, data, jpg = self.q.get(timeout=0.5)
            except queue.Empty:
                kind = jpg = None
            if kind == "d":
                self._write_det(mono, data, jpg)
            elif kind == "i":
                ts = (mono + self.off["offset_ns"]) / 1e9
                self.imu_f.write("%.3f,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f\n" % (
                    (ts,) + tuple(data)))
                self.ni += 1
            elif kind == "r":
                self._close_batch()
                try:
                    self._correct_old()
                except Exception as e:      # never kill the writer for this
                    import sys
                    sys.stderr.write("clock correction failed: %r\n" % e)
                self._open()
                self._session_state("ACTIVE")
            elif kind == "s":
                break
            now = time.monotonic()
            if now - self._last_flush >= FLUSH_S:
                self.det_f.flush()
                self.imu_f.flush()
                self._last_flush = now
            if now - self._last_sync >= FSYNC_S:
                os.fsync(self.det_f.fileno())
                os.fsync(self.imu_f.fileno())
                self._meta("OPEN")
                self._last_sync = now
            if now - self.t0 >= ROTATE_S or self._size() >= ROTATE_B:
                self._close_batch()
                self._open()
        # drain whatever is left, then finalize
        while True:
            try:
                kind, mono, data, jpg = self.q.get_nowait()
            except queue.Empty:
                break
            if kind == "d":
                self._write_det(mono, data, jpg)
            elif kind == "i":
                self.imu_f.write("%.3f,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f\n" % (
                    ((mono + self.off["offset_ns"]) / 1e9,) + tuple(data)))
                self.ni += 1
        self._close_batch()


if __name__ == "__main__":
    import sys
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    bm = BatchManager()
    t_end = time.monotonic() + secs
    nd = ni = 0
    try:
        while time.monotonic() < t_end:
            m = mono_ns()
            bm.det(m, [1, "pothole", 0.9, 1, 2, 3, 4, "", "", 0, "",
                       0.1, 0.2, 1.0, 0.0, 0.0, 0.0])
            nd += 1
            for _ in range(8):
                bm.imu(mono_ns(), (0.1, 0.2, 1.0, 0.0, 0.0, 0.0))
                ni += 1
            time.sleep(0.08)
    finally:
        s = bm.close()
    import glob
    print("session:", s)
    print("batches:", sorted(
        os.path.basename(p) for p in glob.glob(os.path.join(s, "batch_*"))))
    print("det_rows=%d imu_rows=%d dropped=%d" % (nd, ni, bm.dropped))
