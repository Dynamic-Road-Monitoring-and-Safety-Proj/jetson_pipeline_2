#!/usr/bin/env python3
"""NMEA GPS reader (u-blox M6 on /dev/ttyTHS1, 9600 8N1) — thread based.

- Parses RMC (time/date/status/lat/lon/speed) and GGA (quality/sats/hdop).
- A fix counts as VALID only if RMC status=A, GGA quality>=1 (recent) and
  hdop <= MAX_HDOP. Void/old data never becomes a position.
- Every valid fix is stored with its mono time (arrival minus the NMEA
  serial latency). at(mono_ns) INTERPOLATES between the two fixes that
  bracket the requested time. Never extrapolates, never invents (0,0).
- Feeds GPS UTC to Clock so wall time can be confirmed/corrected.
- Env: P2_GPS_DEV (default /dev/ttyTHS1), P2_GPS_LAT_S, P2_MAX_HDOP.
"""
import calendar
import collections
import os
import select
import sys
import termios
import threading
import time

from clock import mono_ns

DEV = os.environ.get("P2_GPS_DEV", "/dev/ttyTHS1")
LAT_S = float(os.environ.get("P2_GPS_LAT_S", "0.57"))  # epoch -> RMC end; measured 2026-11-06 vs NTP (0.15 was 0.42 s short)
MAX_HDOP = float(os.environ.get("P2_MAX_HDOP", "5.0"))
MAX_GAP_NS = 3 * 10 ** 9      # bracket wider than this = not trusted
KNOT = 0.514444


def checksum_ok(line):
    if not line.startswith("$") or "*" not in line:
        return False
    body, _, cs = line[1:].partition("*")
    x = 0
    for ch in body:
        x ^= ord(ch)
    try:
        return x == int(cs[:2], 16)
    except ValueError:
        return False


def _deg(v, hemi):
    if not v or not hemi:
        return None
    dot = v.index(".")
    d = int(v[:dot - 2])
    m = float(v[dot - 2:])
    val = d + m / 60.0
    return -val if hemi in ("S", "W") else val


def parse_rmc(f):
    """f: fields. returns dict or None."""
    if len(f) < 10:
        return None
    out = {"valid": f[2] == "A", "utc_ns": None, "lat": None,
           "lon": None, "speed": None}
    if f[1] and f[9] and len(f[9]) == 6:
        try:
            hh, mm, ss = int(f[1][0:2]), int(f[1][2:4]), float(f[1][4:])
            dd, mo, yy = int(f[9][0:2]), int(f[9][2:4]), int(f[9][4:6])
            t = calendar.timegm((2000 + yy, mo, dd, hh, mm, 0))
            out["utc_ns"] = int(round((t + ss) * 1e9))
        except ValueError:
            pass
    if out["valid"]:
        try:
            out["lat"] = _deg(f[3], f[4])
            out["lon"] = _deg(f[5], f[6])
            out["speed"] = float(f[7]) * KNOT if f[7] else 0.0
        except (ValueError, IndexError):
            out["valid"] = False
    if out["lat"] is None or out["lon"] is None:
        out["valid"] = False
    return out


def parse_gga(f):
    if len(f) < 10:
        return None
    try:
        return {"quality": int(f[6] or 0), "sats": int(f[7] or 0),
                "hdop": float(f[8]) if f[8] else 99.9}
    except ValueError:
        return None


class Gps(object):
    def __init__(self, clock=None, dev=DEV, on_clock_change=None):
        self.dev = dev
        self.clock = clock
        self.on_clock_change = on_clock_change
        self.fixes = collections.deque(maxlen=64)
        self.lock = threading.Lock()
        self.gga = {"quality": 0, "sats": 0, "hdop": 99.9}
        self.gga_mono = 0
        self.last_epoch_mono = 0     # newest RMC epoch (valid or not)
        self.last_rx_mono = 0
        self.rmc_valid = False
        self.n_lines = self.n_bad = 0
        self._pending = None
        self.sats_view = 0
        self._snr_cur = []
        self.snrs = []
        self.lat = self.lon = None
        self.speed = None
        self.stop_ev = threading.Event()
        self.th = None
        self.fd = None

    # ---- lifecycle -------------------------------------------------
    def start(self):
        self.th = threading.Thread(target=self._run, name="gps")
        self.th.daemon = True
        self.th.start()

    def stop(self):
        self.stop_ev.set()
        if self.th:
            self.th.join(2)

    def _open(self):
        fd = os.open(self.dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            a = termios.tcgetattr(fd)
            a[0] = 0
            a[1] = 0
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            a[3] = 0
            a[4] = a[5] = termios.B9600
            a[6][termios.VMIN] = 0
            a[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, a)
        except termios.error:
            pass    # pty (tests) has no baud; plain streaming still works
        return fd

    def _run(self):
        buf = b""
        while not self.stop_ev.is_set():
            if self.fd is None:
                try:
                    self.fd = self._open()
                    buf = b""
                except OSError as e:
                    sys.stderr.write("gps open failed: %s\n" % e)
                    self.stop_ev.wait(2.0)
                    continue
            try:
                r, _, _ = select.select([self.fd], [], [], 0.5)
                if not r:
                    continue
                chunk = os.read(self.fd, 512)
            except OSError as e:
                sys.stderr.write("gps read error: %s\n" % e)
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None
                self.stop_ev.wait(1.0)
                continue
            now = mono_ns()
            buf += chunk
            while b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                self._line(line.decode("ascii", "ignore").strip(), now)
            if len(buf) > 2048:
                buf = b""

    # ---- parsing ---------------------------------------------------
    def _line(self, line, arrival):
        if not line:
            return
        self.n_lines += 1
        if not checksum_ok(line):
            self.n_bad += 1
            return
        self.last_rx_mono = arrival
        f = line[1:line.index("*")].split(",")
        kind = f[0][2:]
        if kind == "RMC":
            self._rmc(parse_rmc(f), arrival)
        elif kind == "GSV" and len(f) >= 4:
            try:
                if f[2] == "1":
                    self._snr_cur = []
                for k in (7, 11, 15, 19):
                    if k < len(f) and f[k]:
                        self._snr_cur.append(int(f[k]))
                self.sats_view = int(f[3] or 0)
                if f[2] == f[1]:
                    self.snrs = self._snr_cur
            except ValueError:
                pass
        elif kind == "GGA":
            g = parse_gga(f)
            if g:
                self.gga, self.gga_mono = g, arrival
                self._finish_pending()

    def _rmc(self, r, arrival):
        # Finalize the previous RMC if its GGA never came, then hold this
        # one until ITS GGA arrives (u-blox order: RMC ... GGA), so the
        # quality/hdop check uses the same epoch instead of the last one.
        self._finish_pending()
        if r is not None:
            self._pending = (r, arrival)

    def _finish_pending(self):
        p, self._pending = self._pending, None
        if p is None:
            return
        r, arrival = p
        epoch = arrival - int(LAT_S * 1e9)
        # Once the clock is GPS-confirmed, the RMC UTC field gives the exact
        # epoch regardless of reader-thread stalls (GIL, fsync, YOLO).
        if (self.clock is not None and self.clock.utc_synced and
                r["utc_ns"] is not None):
            e2 = self.clock.mono_from_utc(r["utc_ns"])
            if abs(e2 - epoch) < 1.0e9:
                epoch = e2
        gga_ok = (arrival - self.gga_mono < 2.5e9 and
                  self.gga["quality"] >= 1 and
                  self.gga["hdop"] <= MAX_HDOP)
        ok = r["valid"] and gga_ok
        self.rmc_valid = ok
        if ok:
            self.lat, self.lon, self.speed = r["lat"], r["lon"], r["speed"]
            with self.lock:
                if not self.fixes or epoch > self.fixes[-1][0]:
                    self.fixes.append((epoch, r["lat"], r["lon"],
                                       r["speed"]))
            if r["utc_ns"] is not None and self.clock is not None:
                if self.clock.gps_time(r["utc_ns"], epoch):
                    if self.on_clock_change:
                        self.on_clock_change()
        # published LAST: fusion treats "epoch newer than T" as "GPS has
        # decided about T", so the fix must already be stored.
        self.last_epoch_mono = max(self.last_epoch_mono, epoch)

    # ---- queries ---------------------------------------------------
    def at(self, m_ns):
        """(valid, lat, lon, speed_mps) at mono time m_ns, interpolated."""
        with self.lock:
            fx = list(self.fixes)
        for a, b in zip(fx, fx[1:]):
            if a[0] <= m_ns <= b[0] and b[0] - a[0] <= MAX_GAP_NS:
                w = (m_ns - a[0]) / float(max(b[0] - a[0], 1))
                return (True, a[1] + (b[1] - a[1]) * w,
                        a[2] + (b[2] - a[2]) * w,
                        a[3] + (b[3] - a[3]) * w)
        if fx and abs(fx[-1][0] - m_ns) < 10 ** 6:
            return True, fx[-1][1], fx[-1][2], fx[-1][3]
        return False, None, None, None

    def status(self):
        now = mono_ns()
        return {"fix": bool(self.rmc_valid and
                            now - self.last_epoch_mono < 3e9),
                "sats": self.gga["sats"], "sats_in_view": self.sats_view,
                "snr_max": max(self.snrs) if self.snrs else None,
                "snr_tracking": len([x for x in self.snrs if x > 0]), "hdop": self.gga["hdop"],
                "quality": self.gga["quality"],
                "lat": self.lat, "lon": self.lon, "speed_mps": self.speed,
                "nmea_age_s": round((now - self.last_rx_mono) / 1e9, 1)
                if self.last_rx_mono else None,
                "lines": self.n_lines, "bad_lines": self.n_bad,
                "device": self.dev}


if __name__ == "__main__":
    from clock import Clock
    c = Clock()
    g = Gps(c)
    g.start()
    try:
        while True:
            time.sleep(1)
            print(g.status())
    except KeyboardInterrupt:
        g.stop()
