#!/usr/bin/env python3
"""Phase 6: boot recovery. Never silently discards stored data.

1. Scan data/sessions/*/batch_*/batch_metadata.json.
2. OPEN batch (power died mid-write): validate both CSVs line by line,
   drop a torn last line, fsync, mark RECOVERABLE (= uploadable as-is).
3. PENDING/READY_TO_UPLOAD: left for the uploader, counted in report.
4. UPLOADED: untouched.
5. Stale ACTIVE session.json from a crash: noted, left for the new session
   to supersede (new runs always create fresh session folders).
Usage: python3 recover.py  (safe to run any time; idempotent)
"""
import csv
import json
import os

DATA = os.environ.get("P2_DATA",
                       "/home/sadakvision/ILGC/jetson_pipeline_2/data")


def valid_csv(path, ncols):
    """Returns (good_rows, dropped). Rewrites file minus torn tail."""
    try:
        with open(path, newline="") as f:
            lines = f.read().splitlines()
    except OSError:
        return 0, 0
    if not lines:
        return 0, 0
    hdr, rows = lines[0], []
    dropped = 0
    for ln in lines[1:]:
        try:
            if len(next(csv.reader([ln]))) == ncols:
                rows.append(ln)
            else:
                dropped += 1
        except Exception:
            dropped += 1
    with open(path, "w", newline="") as f:
        f.write(hdr + "\n" + ("\n".join(rows) + "\n" if rows else ""))
    fd = os.open(path, os.O_RDWR)
    os.fsync(fd)
    os.close(fd)
    return len(rows), dropped


def set_state(meta, status):
    with open(meta) as f:
        m = json.load(f)
    m["status"] = status
    with open(meta, "w") as f:
        f.write(json.dumps(m, indent=1))


def main():
    rep = {"recovered": 0, "pending": 0, "uploaded": 0, "ready": 0}
    base = os.path.join(DATA, "sessions")
    if not os.path.isdir(base):
        print(rep)
        return rep
    for sess in sorted(os.listdir(base)):
        sdir = os.path.join(base, sess)
        for b in sorted(os.listdir(sdir)):
            bdir = os.path.join(sdir, b)
            meta = os.path.join(bdir, "batch_metadata.json")
            if not (b.startswith("batch_") and os.path.isfile(meta)):
                continue
            with open(meta) as f:
                st = json.load(f).get("status")
            ident = "%s/%s" % (sess, b)
            if st == "OPEN":
                gd, dd = valid_csv(os.path.join(bdir, "detections.csv"), 17)
                gi, di = valid_csv(os.path.join(bdir, "imu.csv"), 7)
                set_state(meta, "RECOVERABLE")
                rep["recovered"] += 1
                print("RECOVERED %s det=%d imu=%d dropped=%d" %
                      (ident, gd, gi, dd + di))
            elif st in ("PENDING", "READY_TO_UPLOAD", "RECOVERABLE"):
                rep["pending"] += 1
            elif st == "UPLOADED":
                rep["uploaded"] += 1
    print(rep)
    return rep


if __name__ == "__main__":
    main()
