#!/usr/bin/env python3
"""Live GPS monitor. Reads the port directly (pipeline must be stopped),
or, if the pipeline is running, shows its status.json instead."""
import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipe2"))
from common import DATA


def show(g, src):
    fix = "FIX " if g["fix"] else "NO FIX"
    print("%s [%s] sats_used=%s in_view=%s tracking=%s snr_max=%s hdop=%s "
          "lat=%s lon=%s speed=%s nmea_age=%ss bad=%s" % (
              time.strftime("%H:%M:%S"), src, g["sats"],
              g.get("sats_in_view"), g.get("snr_tracking"), g.get("snr_max"),
              g["hdop"], g["lat"], g["lon"],
              None if g["speed_mps"] is None else round(g["speed_mps"], 1),
              g["nmea_age_s"], g["bad_lines"]), "<<", fix)


def advice(g, n_bad_secs):
    if g["nmea_age_s"] is None or g["nmea_age_s"] > 3:
        return "NO DATA from module: check wiring/power (LED), port in use?"
    if g["fix"]:
        return "GOOD: fix acquired"
    if (g.get("snr_tracking") or 0) == 0:
        return "module OK, 0 satellites tracked: antenna needs clear sky (window/outside)"
    return "tracking %s sats (snr_max %s): wait for fix (cold start up to ~15 min)" % (
        g["snr_tracking"], g["snr_max"])


def main():
    status = os.path.join(DATA, "status.json")
    import fcntl
    lock = open(os.path.join(DATA, "pipe2.lock"), "a+") if os.path.isdir(DATA) else None
    running = False
    if lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
        except OSError:
            running = True
    if running:
        print("pipeline is running -> showing its live GPS status (Ctrl+C to quit)")
        while True:
            try:
                g = json.load(open(status))["gps"]
                show(g, "pipe2")
                print("   ", advice(g, 0))
            except Exception as e:
                print("status not ready:", e)
            time.sleep(2)
    from clock import Clock
    from gps import Gps
    g = Gps(Clock())
    g.start()
    print("reading %s directly (Ctrl+C to quit)" % g.dev)
    try:
        while True:
            time.sleep(2)
            s = g.status()
            show(s, "direct")
            print("   ", advice(s, 0))
    except KeyboardInterrupt:
        g.stop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
