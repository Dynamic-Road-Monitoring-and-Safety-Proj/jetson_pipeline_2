#!/usr/bin/env python3
"""Phase 5: upload worker (DORMANT stub — no network until API exists).

Scans data/sessions/*/batch_*/ for READY_TO_UPLOAD, PENDING or RECOVERABLE batches.
UPLOAD_ENABLED=0 (default): logs what WOULD upload, touches nothing.
UPLOAD_ENABLED=1: POSTs multipart (detections.csv + imu.csv + metadata)
  to P2_UPLOAD_URL, expects JSON {"ok": true}. Idempotency key:
  session_id + batch_id (server must dedup on it).
Fail (any error/timeout): state -> PENDING, attempts+1, exponential backoff
  (30s, 60s, 120s ... capped 10min). Never deletes before ACK.
Usage: UPLOAD_ENABLED=0 python3 upload.py        # dry run, once
       UPLOAD_ENABLED=1 P2_UPLOAD_URL=http://x python3 upload.py  # live loop
"""
import json
import os
import sys
import time
import urllib.request

from common import DATA, atomic_json, read_json
ENABLED = os.environ.get("UPLOAD_ENABLED", "0") == "1"
URL = os.environ.get("P2_UPLOAD_URL", "")
BACKOFF = [30, 60, 120, 300, 600]


def all_batches():
    out = []
    base = os.path.join(DATA, "sessions")
    if not os.path.isdir(base):
        return out
    for sess in sorted(os.listdir(base)):
        sdir = os.path.join(base, sess)
        if not os.path.isdir(sdir):
            continue
        for b in sorted(os.listdir(sdir)):
            bdir = os.path.join(sdir, b)
            meta = os.path.join(bdir, "batch_metadata.json")
            if b.startswith("batch_") and os.path.isfile(meta):
                out.append((sdir, bdir, meta))
    return out


def set_state(meta, status, attempts=None):
    m = read_json(meta)
    if m is None:
        return
    m["status"] = status
    if attempts is not None:
        m["upload_attempts"] = attempts
    atomic_json(meta, m)


def build_body(bdir, meta):
    """multipart/form-data with the 3 batch files + identity fields."""
    import uuid
    bnd = uuid.uuid4().hex.encode()
    with open(meta) as f:
        m = json.load(f)
    parts = []
    for k in ("session_id", "batch_id"):
        parts.append(b"--" + bnd + b"\r\nContent-Disposition: form-data; "
                     b'name="%s"\r\n\r\n%s\r\n' % (k.encode(), m[k].encode()))
    for name in ("detections.csv", "imu.csv", "batch_metadata.json"):
        with open(os.path.join(bdir, name), "rb") as f:
            data = f.read()
        parts.append(b"--" + bnd + b'\r\nContent-Disposition: form-data; '
                     b'name="file"; filename="%s"\r\n\r\n' % name.encode()
                     + data + b"\r\n")
    return b"".join(parts) + b"--" + bnd + b"--\r\n", bnd


def try_upload(bdir, meta):
    body, bnd = build_body(bdir, meta)
    req = urllib.request.Request(
        URL, data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" +
                 bnd.decode()},
        method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r).get("ok") is True


def once():
    did = {"checked": 0, "done": 0, "pending": 0}
    for _, bdir, meta in all_batches():
        m = read_json(meta)
        st = m.get("status") if m else None
        if st not in ("READY_TO_UPLOAD", "PENDING", "RECOVERABLE"):
            continue
        did["checked"] += 1
        ident = "%s/%s" % (m["session_id"], m["batch_id"])
        if not ENABLED:
            print("WOULD upload %s (dormant, no network)" % ident)
            continue
        set_state(meta, "UPLOADING", m.get("upload_attempts", 0))
        try:
            ok = try_upload(bdir, meta)
        except Exception as e:
            print("FAIL %s: %s" % (ident, e))
            ok = False
        if ok:
            set_state(meta, "UPLOADED")
            did["done"] += 1
            print("UPLOADED %s" % ident)
        else:
            att = m.get("upload_attempts", 0) + 1
            set_state(meta, "PENDING", att)
            did["pending"] += 1
    return did


def main():
    if not ENABLED:
        print(once())
        return
    if not URL:
        print("set P2_UPLOAD_URL to enable live upload")
        return
    for _, _, meta in all_batches():     # single worker: stale UPLOADING
        m = read_json(meta)
        if m and m.get("status") == "UPLOADING":
            set_state(meta, "PENDING")
    fails = 0
    while True:
        try:
            d = once()
            fails = 0 if d["done"] or not d["pending"] else fails + 1
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("worker error: %s" % e)
            fails += 1
        time.sleep(BACKOFF[min(fails, len(BACKOFF) - 1)] if fails else 5)


if __name__ == "__main__":
    main()
