#!/usr/bin/env python3
"""Phase 1: raw IMU log @100Hz, stdlib only. NO analytics columns
(no spike/peak/severity — server computes those later).
Schema: mono_ns,sys_ns,ax,ay,az,gx,gy,gz
"""
import fcntl
import os
import sys
import time

I2C_BUS = "/dev/i2c-1"
ADDR = 0x68
I2C_SLAVE = 0x0703
RATE_HZ = 100
ACCEL_SCALE = 16384.0
GYRO_SCALE = 131.0


def signed(h, l):
    v = (h << 8) | l
    return v - 65536 if v > 32767 else v


class MPU(object):
    def __init__(self):
        self.fd = os.open(I2C_BUS, os.O_RDWR)
        fcntl.ioctl(self.fd, I2C_SLAVE, ADDR)
        os.write(self.fd, bytes([0x6B, 0]))
        time.sleep(0.05)

    def read(self):
        os.write(self.fd, bytes([0x3B]))
        b = os.read(self.fd, 14)
        return (signed(b[0], b[1]) / ACCEL_SCALE,
                signed(b[2], b[3]) / ACCEL_SCALE,
                signed(b[4], b[5]) / ACCEL_SCALE,
                signed(b[8], b[9]) / GYRO_SCALE,
                signed(b[10], b[11]) / GYRO_SCALE,
                signed(b[12], b[13]) / GYRO_SCALE)


def main(path=None):
    mpu = MPU()
    out = open(path, "a", buffering=1) if path else sys.stdout
    if path and os.path.getsize(path) == 0:
        out.write("mono_ns,sys_ns,ax,ay,az,gx,gy,gz\n")
    dt = 1.0 / RATE_HZ
    t_next = time.monotonic()
    n = 0
    try:
        while True:
            mono_ns = int(time.monotonic() * 1e9)
            sys_ns = int(time.time() * 1e9)
            ax, ay, az, gx, gy, gz = mpu.read()
            out.write("%d,%d,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f\n"
                      % (mono_ns, sys_ns, ax, ay, az, gx, gy, gz))
            n += 1
            t_next += dt
            sleep = t_next - time.monotonic()
            if sleep > 0:
                time.sleep(sleep)
            else:
                t_next = time.monotonic()
    except KeyboardInterrupt:
        sys.stderr.write("imu rows=%d\n" % n)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
