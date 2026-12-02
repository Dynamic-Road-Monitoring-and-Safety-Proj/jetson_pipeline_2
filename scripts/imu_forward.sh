#!/bin/bash
# Find which IMU axis points to car front (slide test)
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO/tools/imu_forward.py" "$@"
