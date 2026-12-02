#!/bin/bash
# Run Pipeline 2 in the foreground (Ctrl+C stops cleanly). For testing.
# In the car the systemd service does this automatically at boot.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if systemctl is-active --quiet pipe2 2>/dev/null; then
  echo "pipe2 service is already running (it owns camera/GPS/IMU)."
  echo "stop it first:  sudo systemctl stop pipe2"; exit 1
fi
cd "$REPO/pipe2" && exec python3 run_pipe2.py
