#!/usr/bin/env python3
"""Build a contact-sheet HTML to check detections by eye.

Usage: review_session.py [SESSION_DIR_OR_ID]    (default: newest session)
Writes data/review/<session>.html (outside the batch folders, so the uploader
never sees it). Every card = one saved frame: the raw JPEG with the boxes of
ALL rows of that frame drawn from detections.csv, plus class/conf/time/GPS/IMU.

View it from your laptop:
   cd ~/ILGC/jetson_pipeline_2/data && python3 -m http.server 8000
   open http://<jetson-ip>:8000/review/<session>.html
"""
import csv
import glob
import html


def E(x):
    return html.escape(str(x), quote=True)

import os
import sys
import time

DATA = os.path.abspath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "data"))
DATA = os.environ.get("P2_DATA", DATA)


def find_session(arg):
    base = os.path.join(DATA, "sessions")
    if arg:
        p = arg if os.path.isdir(arg) else os.path.join(base, arg)
        if os.path.isdir(p):
            return os.path.abspath(p)
        sys.exit("no such session: %s" % arg)
    ss = sorted(glob.glob(os.path.join(base, "session_*")))
    if not ss:
        sys.exit("no sessions in %s" % base)
    return ss[-1]


def main():
    sess = find_session(sys.argv[1] if len(sys.argv) > 1 else None)
    sid = os.path.basename(sess)
    cards = []      # (ts, batch, image_rel, [rows])
    nrows = 0
    for bdir in sorted(glob.glob(os.path.join(sess, "batch_*"))):
        p = os.path.join(bdir, "detections.csv")
        if not os.path.exists(p):
            continue
        by_img = {}
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                nrows += 1
                img = (r.get("image") or "").strip()
                if img and os.path.exists(os.path.join(bdir, img)):
                    by_img.setdefault(img, []).append(r)
        for img, rows in by_img.items():
            cards.append((float(rows[0]["timestamp"]), os.path.basename(bdir),
                          img, rows))
    cards.sort(key=lambda c: c[0])
    classes = sorted({r["class"] for c in cards for r in c[3]})
    out = []
    for ts, b, img, rows in cards:
        src = "../sessions/%s/%s/%s" % (sid, b, img)
        boxes = "".join(
            '<rect x="%.0f" y="%.0f" width="%.0f" height="%.0f" class="bx"/>'
            '<text x="%.0f" y="%.0f" class="tx">%s %s</text>' % (
                float(r["x1"]), float(r["y1"]),
                float(r["x2"]) - float(r["x1"]),
                float(r["y2"]) - float(r["y1"]),
                float(r["x1"]), max(14, float(r["y1"]) - 5),
                E(r["class"]), E(r["confidence"])) for r in rows)
        lines = []
        for r in rows:
            gps = ("<a href='https://www.openstreetmap.org/?mlat=%s&mlon=%s"
                   "#map=19/%s/%s' target=_blank>%s, %s</a>" % (
                       E(r["latitude"]), E(r["longitude"]), E(r["latitude"]),
                       E(r["longitude"]), E(r["latitude"]), E(r["longitude"]))
                   if r["gps_valid"] == "1" else "<b>no GPS</b>")
            lines.append(
                "<div class='row'><b>%s</b> %s &middot; track %s "
                "&middot; %s m/s &middot; accel %s,%s,%s</div>" % (
                    E(r["class"]), E(r["confidence"]), E(r["track_id"]),
                    E(r["speed_mps"] or "-"), E(r["accel_x"] or "-"),
                    E(r["accel_y"] or "-"), E(r["accel_z"] or "-"))
                + "<div>" + gps + "</div>")
        t = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts))
        out.append(
            "<div class='card' data-cls='%s'><div class='wrap'>"
            "<img src='%s' loading=lazy onload=\"var s=this.nextElementSibling;"
            "s.setAttribute('viewBox','0 0 '+this.naturalWidth+' '+"
            "this.naturalHeight)\"><svg>%s</svg></div>"
            "<div class='meta'><div>%s UTC &middot; %s</div>%s</div></div>" % (
                "|".join(sorted({E(r["class"]) for r in rows})),
                E(src), boxes, t, b, "".join(lines)))
    page = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Review %s</title><style>
body{font:14px system-ui;margin:12px;background:#111;color:#eee}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:12px}
.card{background:#1d1d1d;border-radius:8px;overflow:hidden}
.wrap{position:relative}.wrap img{width:100%%;display:block}
.wrap svg{position:absolute;left:0;top:0;width:100%%;height:100%%}
.bx{fill:none;stroke:#ff0;stroke-width:3}.tx{fill:#ff0;font:20px sans-serif}
.meta{padding:8px}a{color:#8cf}.row{margin-top:4px}
button{margin:2px;padding:4px 10px}
</style>
<h2>%s</h2><p>%d images, %d detection rows. Boxes come from detections.csv.</p>
<div><button onclick="f('')">all</button>%s</div><div class=grid id=g>%s</div>
<script>function f(c){document.querySelectorAll('.card').forEach(function(e){
e.style.display=(!c||e.dataset.cls.split('|').indexOf(c)>=0)?'':'none'})}</script>""" % (
        E(sid), E(sid), len(cards), nrows,
        "".join("<button data-c=\"%s\" onclick=\"f(this.dataset.c)\">%s</button>" % (E(c), E(c))
                for c in classes), "".join(out))
    od = os.path.join(DATA, "review")
    os.makedirs(od, exist_ok=True)
    path = os.path.join(od, sid + ".html")
    with open(path, "w") as f:
        f.write(page)
    print("%d images / %d rows -> %s" % (len(cards), nrows, path))
    print("view: cd %s && python3 -m http.server 8000  "
          "-> http://<jetson-ip>:8000/review/%s.html" % (DATA, sid + ""))


if __name__ == "__main__":
    main()
