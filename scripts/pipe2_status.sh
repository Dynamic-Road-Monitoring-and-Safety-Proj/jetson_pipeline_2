#!/bin/bash
# One-glance health of Pipeline 2 (service state + live counters).
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
systemctl is-active pipe2 2>/dev/null | sed 's/^/service: /'
P2_STATUS="$REPO/data/status.json" python3 - <<'P'
import json,os,time
p=os.environ["P2_STATUS"]
try:
    s=json.load(open(p)); age=time.time()-os.path.getmtime(p)
    g=s["gps"]
    print("status age %.0fs (>15s = pipeline not running)"%age)
    print("session %s %s uptime %ss"%(s["session"],s["batch"],s["uptime_s"]))
    print("camera %s fps | yolo %s fps | detections %s | rows %s (with gps %s)"%(s["camera"]["fps"],s["yolo_fps"],s["detections"],s["rows_written"],s["rows_with_gps"]))
    print("imu rows %s errors %s | writer queue %s dropped %s | disk free %s MB"%(s["imu"]["rows"],s["imu"]["errors"],s["writer_queue"],s["dropped"],s["disk_free_mb"]))
    print("gps fix=%s sats=%s in_view=%s lat=%s lon=%s | clock=%s synced=%s"%(g["fix"],g["sats"],g.get("sats_in_view"),g["lat"],g["lon"],s["clock"]["source"],s["clock"]["utc_synced"]))
except Exception as e:
    print("no status:",e)
P
