# GPS M6 check commands (user-confirmed 2026-10-05)

UART: /dev/ttyTHS1, 9600 baud, wiring M6-TX->pin10, M6-RX->pin8,
VCC->pin17 (3V3), GND->pin9. User in `tty` group (re-login needed once).

STATUS 2026-10-05: UART comms PROVEN (void NMEA: GPRMC V, GGA 0, 00 sats).
Pins + baud frozen — do not change. Remaining: satellite FIX (module needs
clear sky 5–10 min; first fix slow). Antenna/module suspect only if still
00 sats after that.

UART: /dev/ttyTHS1, 9600 baud, wiring M6-TX->pin10, M6-RX->pin8,
VCC->pin17 (3V3), GND->pin9. User in `tty` group (re-login needed once).

```bash
stty -F /dev/ttyTHS1 -a                        # expect speed 9600, cs8
timeout 10 cat /dev/ttyTHS1                    # NMEA lines = transmitting
timeout 20 cat /dev/ttyTHS1 | grep -E 'GPRMC|GPGGA'
ls -l /dev/ttyTHS1                             # expect crw-rw---- root tty
sudo fuser -v /dev/ttyTHS1                     # who holds the port
groups                                         # must include tty
```

Fix indicators: `GPRMC ... A` = valid, `V` = void; GGA quality `1` = fix
(+ satellite count), `0` = none. No LED + silence = power/wiring, not signal.
Module needs sky view (window/outside); first fix takes minutes.
