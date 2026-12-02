#!/bin/bash
# IMU preview. live: bash imu_preview.sh   pose snapshot: bash imu_preview.sh snap flat
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO/tools/imu_preview.py" "$@"
