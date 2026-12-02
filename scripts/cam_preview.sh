#!/bin/bash
# Live camera view on the Jetson screen.  bash cam_preview.sh          (plain)
#                                         bash cam_preview.sh --detect (with pothole boxes)
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if systemctl is-active --quiet pipe2 2>/dev/null; then
  echo "pipe2 service owns the camera. Stop it first:  sudo systemctl stop pipe2"
  echo "(afterwards start it again:  sudo systemctl restart pipe2)"; exit 1
fi
exec python3 "$REPO/tools/cam_preview.py" "$@"
