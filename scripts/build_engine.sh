#!/bin/bash
# Build the TensorRT FP16 engine on first setup (or after a fresh clone).
# Usage: sudo bash scripts/build_engine.sh [models/name.onnx]
# Default: models/nanoC_best.onnx -> models/nanoC_best.engine
# Takes a few minutes on the Nano (RAM is tight: stop the service first).
[ "$(id -u)" -ne 0 ] && exec sudo bash "$0" "$@"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
M="$REPO/models"
ONNX="${1:-$M/nanoC_best.onnx}"
[ -f "$ONNX" ] || { echo "usage: build_engine.sh model.onnx"; exit 2; }
NAME=$(basename "$ONNX" .onnx)
systemctl stop pipe2 2>/dev/null || true
echo "== building $NAME.engine (FP16, few minutes)"
/usr/src/tensorrt/bin/trtexec --onnx="$ONNX" --saveEngine="$M/$NAME.engine.tmp" \
  --fp16 --workspace=1024 > /tmp/trt_build.log 2>&1 \
  || { echo "BUILD FAILED, see /tmp/trt_build.log"; tail -n 10 /tmp/trt_build.log; exit 1; }
mv "$M/$NAME.engine.tmp" "$M/$NAME.engine"
echo "RESULT: $M/$NAME.engine built (models/model.json must point at it)"
