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
import struct
import sys
import termios
import threading
import time

from clock import mono_ns

DEV = os.environ.get("P2_GPS_DEV", "/dev/ttyTHS1")
LAT_S = float(os.environ.get("P2_GPS_LAT_S", "0.57"))  # epoch -> RMC end; measured 2026-11-06 vs NTP (0.15 was 0.42 s short)
MAX_HDOP = float(os.environ.get("P2_MAX_HDOP", "5.0"))
MIN_SATS = int(os.environ.get("P2_MIN_SATS", "4"))   # 3 sats = 2D fix, poor accuracy
HZ = int(os.environ.get("P2_GPS_HZ", "1"))   # 1 (factory) or 5 (UBX config)
MAX_GAP_NS = 3 * 10 ** 9      # bracket wider than this = not trusted
KNOT = 0.514444


def ubx(cls, mid, payload):
    body = bytes([cls, mid]) + struct.pack("<H", len(payload)) + payload
    a = b = 0
    for x in body:
        a = (a + x) & 0xFF
        b = (b + a) & 0xFF
    return b"\xb5\x62" + body + bytes([a, b])


def ubx_prt(baud):
    """CFG-PRT UART1: 8N1, UBX+NMEA in/out."""
    return ubx(0x06, 0x00, struct.pack("<BBHIIHHHH", 1, 0, 0, 0x08D0, baud,
                                       0x0003, 0x0003, 0, 0))


def ubx_rate(ms):
    """CFG-RATE: measurement period, 1 nav solution per measurement, UTC."""
    return ubx(0x06, 0x08, struct.pack("<HHH", ms, 1, 0))


def ubx_msgs(hz):
    """CFG-MSG: keep RMC+GGA every epoch, GSV once per second; drop
    GLL/GSA/VTG when hz>1 (bandwidth); factory rates when hz==1."""
    f = 1 if hz == 1 else 0
    return [ubx(0x06, 0x01, bytes([0xF0, 0x04, 1])),
            ubx(0x06, 0x01, bytes([0xF0, 0x00, 1])),
            ubx(0x06, 0x01, bytes([0xF0, 0x03, hz])),
            ubx(0x06, 0x01, bytes([0xF0, 0x01, f])),
            ubx(0x06, 0x01, bytes([0xF0, 0x02, f])),
            ubx(0x06, 0x01, bytes([0xF0, 0x05, f]))]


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
        self._cfd = None
        self.clock = clock
        self.on_clock_change = on_clock_change
        self.fixes = collections.deque(maxlen=64 * max(HZ, 1))
        self.lock = threading.Lock()
        self.gga = {"quality": 0, "sats": 0, "hdop": 99.9}
        self.gga_mono = 0
        self.last_epoch_mono = 0     # newest RMC epoch (valid or not)
        self.last_rx_mono = 0
        self.rmc_valid = False
        self.n_lines = self.n_bad = 0
        self._pending = None
        self.baud = None
        self.hz_active = 1
        self.collect = False
        self.lat_samples = []
        self._rx = collections.deque(maxlen=40)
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

    # ---- port / module configuration -------------------------------
    def _open(self, baud=9600):
        fd = os.open(self.dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            sp = {9600: termios.B9600, 38400: termios.B38400}[baud]
            a = termios.tcgetattr(fd)
            a[0] = 0
            a[1] = 0
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            a[3] = 0
            a[4] = a[5] = sp
            a[6][termios.VMIN] = 0
            a[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, a)
        except termios.error:
            pass    # pty (tests) has no baud; plain streaming still works
        self._cfd = fd
        return fd

    def _probe(self, fd, secs):
        """True if a checksum-valid NMEA line arrives within secs."""
        end = time.monotonic() + secs
        buf = b""
        while time.monotonic() < end:
            r, _, _ = select.select([fd], [], [], 0.2)
            if not r:
                continue
            try:
                buf += os.read(fd, 512)
            except OSError:
                return False
            for ln in buf.split(b"\n")[:-1]:
                if checksum_ok(ln.decode("ascii", "ignore").strip()):
                    return True
            buf = buf[-200:]
        return False

    @staticmethod
    def _send(fd, frames):
        for fr in frames:
            os.write(fd, fr)
            time.sleep(0.1)

    def _connect(self):
        self._cfd = None
        try:
            return self._connect2()
        except BaseException:
            if self._cfd is not None:
                self._cl(self._cfd)
            raise

    def _cl(self, fd):
        if self._cfd == fd:
            self._cfd = None
        os.close(fd)

    def _connect2(self):
        """Open the port, find the module's baud (38400 if we configured it
        earlier and it was not power-cycled, else 9600), then bring it to
        the wanted mode: HZ>1 -> 38400 baud + 5 Hz RMC/GGA; HZ==1 -> factory
        9600/1 Hz. Any failure falls back to a working 9600 stream — GPS
        must never be lost because of the optimisation."""
        fd, baud = None, None
        for b in (38400, 9600):
            f = self._open(b)
            if self._probe(f, 2.0):
                fd, baud = f, b
                break
            self._cl(f)
        if fd is None:
            return None
        self.hz_active = 1
        if HZ > 1:
            if baud == 9600:
                self._send(fd, [ubx_prt(38400)])
                self._cl(fd)
                fd = self._open(38400)
                if not self._probe(fd, 3.0):
                    self._cl(fd)
                    fd = self._open(9600)
                    if not self._probe(fd, 3.0):
                        self._cl(fd)
                        return None
                    sys.stderr.write("gps: 38400 switch failed, "
                                     "staying 9600/1Hz\n")
                    self.baud = 9600
                    return fd
                baud = 38400
            self._send(fd, [ubx_rate(1000 // HZ)] + ubx_msgs(HZ))
        elif baud == 38400:        # back to factory mode
            self._send(fd, [ubx_rate(1000)] + ubx_msgs(1) +
                       [ubx_prt(9600)])
            self._cl(fd)
            fd = self._open(9600)
            if not self._probe(fd, 3.0):
                self._cl(fd)
                return None
            baud = 9600
        self.baud = baud
        self.hz_active = HZ if baud == 38400 else 1
        return fd

    def _run(self):
        buf = b""
        while not self.stop_ev.is_set():
            if self.fd is None:
                try:
                    self.fd = self._connect()
                except OSError as e:
                    sys.stderr.write("gps open failed: %s\n" % e)
                    self.fd = None
                if self.fd is None:
                    self.stop_ev.wait(2.0)
                    continue
                buf = b""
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
        i = line.find("$")      # UBX ACK bytes may prefix an NMEA line
        if i > 0:
            line = line[i:]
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
        self._rx.append(arrival)
        if self.collect and r["utc_ns"] is not None:
            sys_off = int(time.time() * 1e9) - mono_ns()
            self.lat_samples.append((arrival + sys_off - r["utc_ns"]) / 1e9)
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
                  self.gga["sats"] >= MIN_SATS and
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
                "baud": self.baud, "hz_cfg": self.hz_active,
                "rate_hz": round((len(self._rx) - 1) * 1e9 /
                                 max(self._rx[-1] - self._rx[0], 1), 2)
                if len(self._rx) > 2 else None,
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
