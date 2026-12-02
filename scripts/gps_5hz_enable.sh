#!/bin/bash
[ "$(id -u)" -ne 0 ] && exec sudo bash "$0" "$@"   # self-elevate
# Run with:  sudo bash scripts/gps_5hz_enable.sh
# Stops the pipeline, tests GPS at 1 Hz (baseline latency) then 5 Hz / 38400
# baud on the real module. If 5 Hz passes: enables it for the service (with
# the measured NMEA latency); if not: module is put back to 1 Hz / 9600.
# Pipeline is restarted at the end either way.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
U="${SUDO_USER:-$USER}"
T="$REPO/tools/gps_rate_test.py"
run() { runuser -u "$U" -- python3 -u "$T" "$@"; }
systemctl stop pipe2; sleep 2
trap 'systemctl start pipe2' EXIT
echo "== baseline 1 Hz / 9600"; run 1 20 | tee /tmp/gps1.txt
echo "== 5 Hz / 38400";        run 5 40 | tee /tmp/gps5.txt
LAT=$(grep -o 'LAT=[0-9.]*' /tmp/gps5.txt | head -1 | cut -d= -f2)
if [ -z "$LAT" ]; then echo "No NTP-measured latency (no internet/NTP?) -> refusing to enable 5 Hz with a guessed latency"; fi
if [ -n "$LAT" ] && tail -1 /tmp/gps5.txt | grep -q PASS; then
  mkdir -p /etc/systemd/system/pipe2.service.d
  { echo "[Service]"; echo "Environment=P2_GPS_HZ=5"
    echo "Environment=P2_GPS_LAT_S=$LAT"; } > /etc/systemd/system/pipe2.service.d/gps.conf
  systemctl daemon-reload
  echo "RESULT: 5 Hz ENABLED (latency ${LAT:-default})"
else
  echo "RESULT: 5 Hz FAILED -> restoring 1 Hz / 9600"
  rm -f /etc/systemd/system/pipe2.service.d/gps.conf; systemctl daemon-reload
  run 1 12 | tail -2
fi
systemctl start pipe2; sleep 3; systemctl is-active pipe2
