#!/usr/bin/env python3
"""Hardware test of GPS rate/baud config. Pipeline must be STOPPED.
Usage: gps_rate_test.py HZ SECS     (HZ read by pipe2/gps.py via P2_GPS_HZ)
Prints: BAUD= RATE= BAD= FIX= LAT=<seconds NMEA-end-after-UTC-epoch, vs the
NTP-synced system clock> and PASS/FAIL. Exit 0 = PASS."""
import os, subprocess, sys, time
hz = int(sys.argv[1]) if len(sys.argv) > 1 else 5
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 30
os.environ["P2_GPS_HZ"] = str(hz)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipe2"))
from clock import Clock
from gps import Gps

from clock import ntp_synced
ntp = "yes" if ntp_synced() else "no"
g = Gps(Clock())
g.collect = True
g.start()
time.sleep(10)            # connect + (re)configure + settle
g.lat_samples = []
b0, l0 = g.n_bad, g.n_lines
time.sleep(secs)
st = g.status()
n = g.n_lines - l0
bad = (g.n_bad - b0)
samp = sorted(g.lat_samples)
lat = samp[len(samp) // 2] if samp else None
g.stop()
print("BAUD=%s HZ_CFG=%s RATE=%s LINES=%d BAD=%d FIX=%s SATS=%s HDOP=%s NTP=%s" % (
    st["baud"], st["hz_cfg"], st["rate_hz"], n, bad, st["fix"], st["sats"], st["hdop"], ntp))
if lat is not None and len(samp) >= 5 and ntp == "yes":
    print("LAT=%.3f (n=%d, spread %.3f..%.3f)" % (lat, len(samp), samp[len(samp) // 10], samp[-(len(samp) // 10) - 1]))
want_rate = float(hz)
ok = (st["rate_hz"] is not None and abs(st["rate_hz"] - want_rate) < 0.15 * want_rate + 0.2
      and st["hz_cfg"] == hz and (hz == 1 or st["baud"] == 38400)
      and bad <= max(2, 0.02 * n))
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
