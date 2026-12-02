#!/bin/bash
# GPS live check. Works whether or not the pipeline is running.
# Put the antenna (ceramic square UP) at a window/outside, run this, wait.
# "tracking N sats" = antenna works; "FIX" = position valid.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO/tools/gps_monitor.py"
