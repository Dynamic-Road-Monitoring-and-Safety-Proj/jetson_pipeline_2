#!/usr/bin/env python3
"""MPU6050 reader @100Hz — stdlib only, self-healing.

Config (set on every (re)init):
  accel +-8 g (4096 LSB/g)  — +-2 g would clip on pothole hits
  gyro  +-500 dps (65.5 LSB/dps)
  DLPF 94 Hz, internal rate 100 Hz (SMPLRT_DIV=9)
Raw values only (no analytics). Units: accel in g, gyro in deg/s.
Timestamp = mid-point of the I2C read on the shared mono clock.
An I2C error never kills the thread: re-init with backoff, count errors.
"""
import ctypes
import fcntl
import os
import sys
import threading
import time

from clock import mono_ns

I2C_BUS = os.environ.get("P2_I2C", "/dev/i2c-1")
ADDR = 0x68
I2C_SLAVE = 0x0703
I2C_RDWR = 0x0707
I2C_M_RD = 0x0001


class _Msg(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint16), ("flags", ctypes.c_uint16),
                ("len", ctypes.c_uint16), ("buf", ctypes.c_void_p)]


class _Data(ctypes.Structure):
    _fields_ = [("msgs", ctypes.POINTER(_Msg)), ("nmsgs", ctypes.c_uint32)]
RATE_HZ = 100
ACCEL_SCALE = 4096.0    # +-8 g
GYRO_SCALE = 65.5       # +-500 dps


# Car frame: x = forward, y = left, z = up (right-handed). Each entry is the
# sensor axis (with sign) that supplies that car axis. Mount decided
# 2026-11-10: sensor +Z -> front, sensor +X -> up (gravity), so sensor +Y is
# RIGHT and car-left = -Y. Same proper rotation applies to accel and gyro.
IMU_MAP = os.environ.get("P2_IMU_MAP", "z,-y,x")


def parse_map(spec):
    out = []
    for tok in spec.split(","):
        tok = tok.strip().lower()
        sign = -1.0 if tok.startswith("-") else 1.0
        out.append(("xyz".index(tok.lstrip("+-")), sign))
    if len(out) != 3 or sorted(i for i, _ in out) != [0, 1, 2]:
        raise ValueError("bad P2_IMU_MAP: %r" % spec)
    return out


MAP = parse_map(IMU_MAP)


def signed(h, l):
    v = (h << 8) | l
    return v - 65536 if v > 32767 else v


class MPU(object):
    def __init__(self):
        self.fd = os.open(I2C_BUS, os.O_RDWR)
        try:
            fcntl.ioctl(self.fd, I2C_SLAVE, ADDR)
            self._w(0x6B, 0x01)        # wake, clock = gyro X PLL
            time.sleep(0.05)
            if self._r(0x75, 1)[0] not in (0x68, 0x70, 0x72):
                raise IOError("MPU WHO_AM_I mismatch")
            self._w(0x19, 9)           # sample div -> 100 Hz
            self._w(0x1A, 2)           # DLPF 94 Hz
            self._w(0x1B, 0x08)        # gyro +-500 dps
            self._w(0x1C, 0x10)        # accel +-8 g
        except Exception:
            self.close()               # never leak the fd on failed setup
            raise

    def _w(self, reg, val):
        os.write(self.fd, bytes([reg, val]))

    def _r(self, reg, n):
        """Register read as ONE I2C transaction (write reg + repeated-start
        read), so another process using the bus (preview tools) can never
        interleave between the pointer write and the data read."""
        try:
            wbuf = ctypes.create_string_buffer(bytes([reg]), 1)
            rbuf = ctypes.create_string_buffer(n)
            msgs = (_Msg * 2)(
                _Msg(ADDR, 0, 1, ctypes.cast(wbuf, ctypes.c_void_p)),
                _Msg(ADDR, I2C_M_RD, n, ctypes.cast(rbuf, ctypes.c_void_p)))
            data = _Data(msgs, 2)
            fcntl.ioctl(self.fd, I2C_RDWR, data)
            return rbuf.raw[:n]
        except OSError:
            os.write(self.fd, bytes([reg]))
            return os.read(self.fd, n)

    def read(self, raw=False):
        """(ax,ay,az,gx,gy,gz) in the CAR frame (fwd,left,up) unless raw."""
        r = self.read_raw()
        if raw:
            return r
        a = tuple(r[i] * sg for i, sg in MAP)
        g = tuple(r[3 + i] * sg for i, sg in MAP)
        return a + g

    def read_raw(self):
        b = self._r(0x3B, 14)
        if len(b) != 14:
            raise IOError("short i2c read")
        return (signed(b[0], b[1]) / ACCEL_SCALE,
                signed(b[2], b[3]) / ACCEL_SCALE,
                signed(b[4], b[5]) / ACCEL_SCALE,
                signed(b[8], b[9]) / GYRO_SCALE,
                signed(b[10], b[11]) / GYRO_SCALE,
                signed(b[12], b[13]) / GYRO_SCALE)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


class ImuThread(object):
    """Calls on_sample(mono_ns, (ax,ay,az,gx,gy,gz)) at ~100 Hz."""

    def __init__(self, on_sample):
        self.on_sample = on_sample
        self.stop_ev = threading.Event()
        self.n = 0
        self.errors = 0
        self.last_mono = 0
        self.th = None

    def start(self):
        self.th = threading.Thread(target=self._run, name="imu")
        self.th.daemon = True
        self.th.start()

    def stop(self):
        self.stop_ev.set()
        if self.th:
            self.th.join(2)

    def _run(self):
        mpu = None
        dt = 1.0 / RATE_HZ
        nxt = time.monotonic()
        while not self.stop_ev.is_set():
            try:
                if mpu is None:
                    mpu = MPU()
                    nxt = time.monotonic()
                t0 = mono_ns()
                row = mpu.read()
                t1 = mono_ns()
                self.last_mono = (t0 + t1) // 2
                self.on_sample(self.last_mono, row)
                self.n += 1
            except Exception as e:
                self.errors += 1
                sys.stderr.write("imu error: %s (reinit)\n" % e)
                if mpu:
                    mpu.close()
                mpu = None
                self.stop_ev.wait(0.5)
                continue
            nxt += dt
            s = nxt - time.monotonic()
            if s > 0:
                time.sleep(s)
            else:
                nxt = time.monotonic()
        if mpu:
            mpu.close()


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 3
    rows = []
    it = ImuThread(lambda m, r: rows.append((m, r)))
    it.start()
    time.sleep(secs)
    it.stop()
    print("rows=%d rate=%.1fHz errors=%d last=%s" %
          (len(rows), len(rows) / secs, it.errors,
           [round(x, 3) for x in rows[-1][1]] if rows else None))
