#!/bin/bash
# Swap the detector. Usage: bash scripts/swap_model.sh models/new_model.onnx
# Stops the service (frees RAM for the TensorRT build), builds an FP16 engine,
# smoke-tests it, switches models/model.json to it and ONLY THEN deletes the
# old engine. If anything fails the old model stays active. Service restarts at the end.
[ "$(id -u)" -ne 0 ] && exec sudo bash "$0" "$@"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
U="${SUDO_USER:-$USER}"
M="$REPO/models"
ONNX=$(readlink -f "$1"); [ -f "$ONNX" ] || { echo "usage: swap_model.sh model.onnx"; exit 2; }
NAME=$(basename "$ONNX" .onnx); NEW="$NAME.engine"
trap 'systemctl start pipe2' EXIT
systemctl stop pipe2; sleep 2
OLD=$(python3 -c "import json;print(json.load(open('$M/model.json'))['engine'])")
# never overwrite the engine currently in use: build under a new name if needed
[ "$NEW" = "$OLD" ] && NEW="${NAME}_$(date +%Y%m%d%H%M%S).engine"
echo "== building $NEW (FP16, a few minutes)"
/usr/src/tensorrt/bin/trtexec --onnx="$ONNX" --saveEngine="$M/$NEW.tmp" --fp16 --workspace=1024 > /tmp/trt_build.log 2>&1 \
  || { echo "BUILD FAILED, see /tmp/trt_build.log"; tail -5 /tmp/trt_build.log; rm -f "$M/$NEW.tmp"; exit 1; }
mv "$M/$NEW.tmp" "$M/$NEW"
# class order/size come from the training run (nanoC_best.pt): pothole,crack,manhole,garbage @640
cp "$M/model.json" /tmp/model.json.bak
cat > "$M/model.json.new" <<JSON
{"engine": "$NEW", "imgsz": 640,
 "classes": ["pothole", "crack", "manhole", "garbage"]}
JSON
echo "== smoke test"
sudo -u "$U" env P2_MODEL_CFG="$M/model.json.new" P2_REPO="$REPO" python3 - <<'PY' | tee /tmp/swap_smoke.txt
import os, sys, time, numpy as np
sys.path.insert(0, os.path.join(os.environ["P2_REPO"], "pipe2"))
from yolo import Yolo
y = Yolo()
fr = (np.random.rand(720, 1280, 3) * 255).astype(np.uint8)
for _ in range(5): y(fr)
t = time.time(); n = 40
for _ in range(n): y(fr)
print("SMOKE_OK fps=%.1f" % (n / (time.time() - t)))
y.close()
PY
grep -q SMOKE_OK /tmp/swap_smoke.txt || { echo "SMOKE FAILED -> keeping old model"; rm -f "$M/model.json.new"; [ "$NEW" != "$OLD" ] && rm -f "$M/$NEW"; exit 1; }
mv "$M/model.json.new" "$M/model.json"
[ "$OLD" != "$NEW" ] && rm -f "$M/$OLD" && echo "old engine $OLD deleted"
echo "RESULT: now using $NEW"
