#!/usr/bin/env python3
"""One time base for the whole pipeline.

Everything (camera frame, IMU sample, GPS fix) is stamped with the Jetson
monotonic clock (mono_ns) the moment it is received. Matching between
streams happens ONLY on that clock, so streams cannot disagree with each
other. Real time (UTC epoch) is derived once per batch:

    utc_ns = mono_ns + offset_ns

offset_ns starts from the system clock and is confirmed/corrected by GPS
UTC (NMEA) once a fix exists. The Nano may boot offline, so the system
clock is not trusted until GPS confirms it (utc_synced flag in batch meta).
"""
import subprocess
import threading
import time

AGREE_NS = 500 * 10 ** 6   # GPS vs system within 0.5 s -> clock confirmed


def ntp_synced():
    """True if systemd-timesyncd reports the clock synchronized.
    (Old systemd: no 'timedatectl show --value', parse 'status'.)"""
    try:
        out = subprocess.check_output(
            ["timedatectl", "status"], timeout=3,
            env={"LANG": "C", "PATH": "/usr/bin:/bin"}).decode()
    except Exception:
        return False
    for ln in out.splitlines():
        if "synchronized" in ln.lower() and ":" in ln:
            return ln.split(":", 1)[1].strip().lower() == "yes"
    return False


def mono_ns():
    return int(time.monotonic() * 1e9)


class Clock(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.offset_ns = int(time.time() * 1e9) - mono_ns()
        self.utc_synced = False
        self.source = "system"
        self.events = []      # [{mono_ns, old_offset_ns, new_offset_ns, src}]
        self._cand = []

    def utc_ns(self, m_ns):
        return m_ns + self.offset_ns

    def mono_from_utc(self, utc_ns):
        return utc_ns - self.offset_ns

    def utc_s(self, m_ns):
        return (m_ns + self.offset_ns) / 1e9

    def check_system(self):
        """No battery RTC: the system clock can be hours wrong at boot and
        get stepped later by NTP. Until GPS has confirmed UTC, notice such a
        step and adopt it (only if timesyncd reports NTPSynchronized=yes).
        Returns True if the offset changed (caller rotates the batch)."""
        if self.utc_synced:
            return False
        cur = int(time.time() * 1e9) - mono_ns()
        if abs(cur - self.offset_ns) < 10 ** 9:
            return False
        if not ntp_synced():
            return False
        with self.lock:
            if self.utc_synced:      # GPS confirmed while we ran timedatectl
                return False
            old = self.offset_ns
            self.offset_ns = cur
            self.source = "ntp"
            self.events.append({"mono_ns": mono_ns(), "old_offset_ns": old,
                                "new_offset_ns": cur, "src": "ntp"})
        return True

    def snapshot(self):
        with self.lock:
            return {"offset_ns": self.offset_ns,
                    "utc_synced": self.utc_synced, "source": self.source}

    def gps_time(self, gps_utc_ns, epoch_mono_ns):
        """GPS says: at mono epoch_mono_ns the UTC time was gps_utc_ns.
        Needs 3 agreeing samples (within 80 ms of their median) out of a
        sliding window of 6 — a stalled reader thread produces outliers
        that must not set the clock. Then confirms or steps the clock.
        Returns True when the clock state changed (caller rotates batch).
        """
        if self.utc_synced:
            return False
        with self.lock:
            self._cand.append(gps_utc_ns - epoch_mono_ns)
            self._cand = self._cand[-6:]
            if len(self._cand) < 3:
                return False
            med = sorted(self._cand)[len(self._cand) // 2]
            good = [c for c in self._cand if abs(c - med) < 80 * 10 ** 6]
            if len(good) < 3:
                return False
            cand = sorted(good)[len(good) // 2]
            self._cand = []
            sys_off = int(time.time() * 1e9) - mono_ns()
            if abs(cand - sys_off) > AGREE_NS and ntp_synced():
                # NTP-synced system clock disagrees with GPS UTC by >0.5 s:
                # GPS UTC is wrong (u-blox starts with a default leap-second
                # count, can be ~3 s off until it decodes the real one).
                old = self.offset_ns
                self.offset_ns = sys_off
                self.source = "ntp(gps-utc-rejected)"
                self.events.append({"mono_ns": mono_ns(),
                                    "old_offset_ns": old,
                                    "new_offset_ns": sys_off,
                                    "src": "ntp-over-gps"})
                self.utc_synced = True
                return True
            old = self.offset_ns
            # ALWAYS adopt the GPS-derived offset (system clock may be up to
            # AGREE_NS off and is never re-checked otherwise).
            self.offset_ns = cand
            self.source = "gps" if abs(cand - old) > AGREE_NS \
                else "system+gps"
            self.events.append({"mono_ns": mono_ns(),
                                "old_offset_ns": old,
                                "new_offset_ns": cand, "src": "gps"})
            self.utc_synced = True
            return True
