#!/usr/bin/env python3
"""Fake M6 GPS on a pty for testing without satellites.
Usage: fake_nmea.py [--skew SEC] [--void SEC] [--hz 1]
Prints the pty path (feed it via P2_GPS_DEV). Moves east at 10 m/s from a
fixed point. --skew: report UTC shifted by SEC (tests clock-step path).
--void: first SEC seconds report no fix (tests lock acquisition)."""
import argparse, os, pty, time, calendar

ap = argparse.ArgumentParser()
ap.add_argument("--skew", type=float, default=0.0)
ap.add_argument("--void", type=float, default=0.0)
ap.add_argument("--hz", type=float, default=1.0)
a = ap.parse_args()
m, s = pty.openpty()
print(os.ttyname(s), flush=True)

def cs(body):
    x = 0
    for c in body:
        x ^= ord(c)
    return "$%s*%02X\r\n" % (body, x)

LAT0, LON0 = 28.6139, 77.2090
t0 = time.time()
period = 1.0 / a.hz
nxt = int(t0) + 1
while True:
    time.sleep(max(0, nxt - time.time()))
    now = nxt
    nxt += period
    u = time.gmtime(now + a.skew)
    hh = "%02d%02d%02d.00" % (u.tm_hour, u.tm_min, u.tm_sec)
    dd = "%02d%02d%02d" % (u.tm_mday, u.tm_mon, u.tm_year % 100)
    el = now - t0
    if el < a.void:
        out = [cs("GPRMC,,V,,,,,,,,,,N"), cs("GPGGA,,,,,,0,00,99.99,,,,,,")]
    else:
        lon = LON0 + (10.0 * (el - a.void)) / (111320.0 * 0.8767)
        def dm(v, w):
            d = int(abs(v)); mi = (abs(v) - d) * 60
            return "%0*d%07.4f" % (w, d, mi)
        la, lo = dm(LAT0, 2), dm(lon, 3)
        out = [cs("GPRMC,%s,A,%s,N,%s,E,19.44,90.0,%s,,,A" % (hh, la, lo, dd)),
               cs("GPVTG,90.0,T,,M,19.44,N,36.0,K,A"),
               cs("GPGGA,%s,%s,N,%s,E,1,08,1.1,200.0,M,,M,," % (hh, la, lo))]
    try:
        for l in out:
            os.write(m, l.encode())
    except OSError:
        break
