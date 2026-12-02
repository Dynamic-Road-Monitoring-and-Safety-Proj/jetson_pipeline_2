#!/bin/bash
[ "$(id -u)" -ne 0 ] && exec sudo bash "$0" "$@"   # self-elevate
# Install the boot service (run once):  sudo bash scripts/install_pipe2_service.sh
# Starts when the Jetson gets power, restarts after crash/hang, new session each start.
set -e
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
U="${SUDO_USER:-$USER}"
cat > /etc/systemd/system/pipe2.service <<EOF
[Unit]
Description=Pipeline 2 road-condition logger (camera+YOLO+GPS+IMU)
After=multi-user.target
StartLimitIntervalSec=0

[Service]
Type=notify
NotifyAccess=main
User=$U
SupplementaryGroups=dialout video i2c
WorkingDirectory=$REPO/pipe2
Environment=PYTHONUNBUFFERED=1
ExecStartPre=+/bin/sh -c 'chgrp dialout /dev/ttyTHS1; chmod 660 /dev/ttyTHS1; true'
ExecStart=/usr/bin/python3 run_pipe2.py
Restart=always
RestartSec=3
TimeoutStartSec=300
TimeoutStopSec=20
WatchdogSec=90

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl disable --now nvgetty 2>/dev/null || true
systemctl enable pipe2
echo "installed + enabled. Start now with:  sudo systemctl start pipe2"
echo "logs:  journalctl -u pipe2 -f      status:  bash $REPO/scripts/pipe2_status.sh"
