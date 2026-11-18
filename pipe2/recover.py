#!/usr/bin/env python3
"""Boot recovery. Never silently discards stored data. Idempotent.

Run by run_pipe2.py before a new session starts (single instance only).
 - OPEN batch (power died mid-write): drop torn/NUL/short lines, keep the
   rest, recount rows, checksum, mark RECOVERABLE (uploadable as-is).
 - UPLOADING (died mid-upload): -> PENDING (server dedups on session+batch).
 - Unreadable/missing batch_metadata.json next to CSVs: rebuilt, RECOVERABLE.
 - Batch with zero data rows: status EMPTY (kept on disk, not uploaded).
 - Stale ACTIVE session.json: -> INTERRUPTED.
All rewrites are atomic (tmp + fsync + rename).
"""
import glob
import hashlib
import os

from common import (DATA, DET_COLS, DET_COLS_OLD, IMU_COLS, atomic_json,
                    fsync_dir, read_json)

# detections.csv: 19 cols now; a batch left OPEN by the pre-image version has 18
WANT = {"detections.csv": (DET_COLS, DET_COLS_OLD), "imu.csv": (IMU_COLS,)}


def repair_csv(path, ncols):
    """returns (good_rows, dropped_lines). Rewrites file atomically."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return 0, 0
    if not raw:
        return 0, 0
    lines = raw.split(b"\n")
    torn_tail = not raw.endswith(b"\n")
    if torn_tail:
        tail = lines.pop()          # partial last line
    else:
        lines.pop()                 # empty element after final \n
        tail = None
    hdr, rows, dropped = lines[0] if lines else b"", [], 0
    for ln in lines[1:]:
        if b"\x00" in ln or len(ln.split(b",")) not in ncols:
            dropped += 1
        else:
            rows.append(ln)
    if tail:
        dropped += 1
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(hdr + b"\n" + b"".join(r + b"\n" for r in rows))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(os.path.dirname(path))
    return len(rows), dropped


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def main():
    rep = {"recovered": 0, "pending": 0, "uploaded": 0, "ready": 0,
           "empty": 0, "sessions_interrupted": 0}
    base = os.path.join(DATA, "sessions")
    if not os.path.isdir(base):
        print(rep)
        return rep
    for sess in sorted(os.listdir(base)):
        sdir = os.path.join(base, sess)
        if not os.path.isdir(sdir):
            continue
        sj = os.path.join(sdir, "session.json")
        s = read_json(sj)
        if s and s.get("state") == "ACTIVE":
            s["state"] = "INTERRUPTED"
            atomic_json(sj, s)
            rep["sessions_interrupted"] += 1
        for b in sorted(os.listdir(sdir)):
            bdir = os.path.join(sdir, b)
            if not (b.startswith("batch_") and os.path.isdir(bdir)):
                continue
            try:
                _one(rep, sess, b, bdir)
            except Exception as e:      # one bad batch must not stop boot
                print("RECOVER ERROR %s/%s: %r" % (sess, b, e))
                rep["errors"] = rep.get("errors", 0) + 1
    housekeeping(base)
    print(rep)
    return rep


def housekeeping(base, min_free=2 * 10 ** 9):
    """Disk guard: if free space is low, delete oldest UPLOADED batches
    (already ACKed by the server). Never touches un-ACKed data."""
    try:
        import shutil
        if shutil.disk_usage(base).free >= min_free:
            return
        for sess in sorted(os.listdir(base)):
            sdir = os.path.join(base, sess)
            for b in sorted(os.listdir(sdir)):
                bdir = os.path.join(sdir, b)
                m = read_json(os.path.join(bdir, "batch_metadata.json"))
                if m and m.get("status") == "UPLOADED":
                    shutil.rmtree(bdir, ignore_errors=True)
                    print("HOUSEKEEPING removed", sess, b)
                    if shutil.disk_usage(base).free >= min_free:
                        return
    except Exception as e:
        print("housekeeping error", repr(e))


def _one(rep, sess, b, bdir):
    mp = os.path.join(bdir, "batch_metadata.json")
    m = read_json(mp)
    st = m.get("status") if m else None
    ident = "%s/%s" % (sess, b)
    if st in (None, "OPEN"):
        if m is None:
            m = {"session_id": sess, "batch_id": b,
                 "note": "metadata rebuilt by recover"}
        counts, drop = {}, 0
        for t in glob.glob(os.path.join(bdir, "img", "*.tmp")):
            try:
                os.remove(t)        # torn image write (never referenced)
            except OSError:
                pass
        for name, nc in WANT.items():
            g, d = repair_csv(os.path.join(bdir, name), nc)
            counts[name], drop = g, drop + d
        p = [os.path.join(bdir, n) for n in WANT]
        if not all(os.path.exists(x) for x in p):
            m["status"] = "EMPTY"
            rep["empty"] += 1
        elif counts["detections.csv"] + counts["imu.csv"] == 0:
            m["status"] = "EMPTY"
            rep["empty"] += 1
        else:
            m["status"] = "RECOVERABLE"
            m["sha256"] = {n: _sha(os.path.join(bdir, n))
                           for n in WANT}
            rep["recovered"] += 1
        m["det_rows"] = counts["detections.csv"]
        m["imu_rows"] = counts["imu.csv"]
        m["dropped_lines"] = drop
        atomic_json(mp, m)
        print("RECOVERED %s det=%d imu=%d dropped=%d -> %s" % (
            ident, m["det_rows"], m["imu_rows"], drop, m["status"]))
    elif st == "UPLOADING":
        m["status"] = "PENDING"
        atomic_json(mp, m)
        rep["pending"] += 1
        print("REQUEUED %s (was UPLOADING)" % ident)
    elif st in ("PENDING", "RECOVERABLE"):
        rep["pending"] += 1
    elif st == "READY_TO_UPLOAD":
        rep["ready"] += 1
    elif st == "UPLOADED":
        rep["uploaded"] += 1
    elif st == "EMPTY":
        rep["empty"] += 1


if __name__ == "__main__":
    main()
