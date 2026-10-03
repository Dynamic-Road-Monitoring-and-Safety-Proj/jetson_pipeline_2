#!/usr/bin/env python3
"""Phase 1: GPS interface. No module yet -> always invalid, never fabricated.

sample() returns (valid, lat, lon, speed, mono_ns). Callers must check valid
and write empty lat/lon when False. NMEA parsing lands here with the module.
"""


class Gps(object):
    def __init__(self):
        self.valid = False

    def sample(self):
        import time
        return False, None, None, None, int(time.monotonic() * 1e9)


if __name__ == "__main__":
    print(Gps().sample())
