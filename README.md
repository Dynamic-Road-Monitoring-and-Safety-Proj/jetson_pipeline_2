# jetson_pipeline_2 — road condition logger (Jetson Nano)

USB camera -> YOLO (TensorRT FP16) -> IoU tracker -> fusion with GPS
(interpolated) + MPU6050 IMU -> session/batch CSVs with UTC timestamps.
Runs as a systemd service: starts at boot, restarts on crash/hang, new session
per start. Uploader is dormant (backend API undecided). No video clips in v1.

Self-contained: model ONNX in `models/`, ops scripts in `scripts/`, tools in
`tools/`. Data is written to `data/` (git-ignored).

## Hardware

- Jetson Nano 4 GB, JetPack 4.6.x (Python 3.6, TensorRT 8.2, CUDA 10.2)
- USB webcam on `/dev/video0` (MJPG 1280x720; a Logitech C615 was used)
- MPU6050 IMU on `/dev/i2c-1`, address `0x68`
- u-blox NEO-6M GPS on `/dev/ttyTHS1` 9600 8N1:
  GPS TX -> pin 10 (RXD), GPS RX -> pin 8 (TXD), VCC -> pin 17 (3V3), GND -> pin 9
- Power: ignition-switched 5 V; power can be cut at any moment

## Fresh setup

```bash
# 1. Clone
git clone https://github.com/Devyansh99/jetson_pipeline_2.git ~/ILGC/jetson_pipeline_2
cd ~/ILGC/jetson_pipeline_2

# 2. Python deps (JetPack ships OpenCV/TensorRT; pycuda is usually missing)
python3 -c "import cv2, numpy, tensorrt; print('ok')"
pip3 install --user pycuda          # only if `import pycuda` fails

# 3. Build the TensorRT engine from the included ONNX (few minutes, needs RAM)
sudo bash scripts/build_engine.sh   # models/nanoC_best.onnx -> nanoC_best.engine

# 4. GPS port permissions (survives reboot)
echo 'KERNEL=="ttyTHS1", MODE="0660", GROUP="dialout"' | \
  sudo tee /etc/udev/rules.d/99-gps-uart.rules
sudo udevadm control --reload-rules
sudo usermod -aG dialout,video,i2c "$USER"    # log out/in once

# 5. Install + start the boot service
sudo bash scripts/install_pipe2_service.sh
sudo systemctl start pipe2

# 6. Verify
bash scripts/pipe2_status.sh
journalctl -u pipe2 -f
```

First boot without internet/GPS: the clock starts from the last recorded
timestamp and is corrected by NTP or GPS UTC. Rows before a fix have
`gps_valid=0` and blank lat/lon (never invented).

## Scripts (`scripts/`)

| Script | Purpose |
|---|---|
| `install_pipe2_service.sh` | Install/enable `pipe2.service` (self-elevates) |
| `build_engine.sh` | Build `models/*.engine` from `models/*.onnx` (self-elevates) |
| `run_pipe2.sh` | Run the pipeline in the foreground for testing |
| `pipe2_status.sh` | One-glance health (service + live counters from `data/status.json`) |
| `gps_check.sh` | Live GPS monitor (works while the service runs) |
| `gps_5hz_enable.sh` | Test + enable 5 Hz GPS (self-elevates) |
| `cam_preview.sh` | Live camera view; `--detect` draws boxes |
| `imu_preview.sh` | Live IMU / `snap NAME` pose snapshot |
| `imu_forward.sh` | Slide test to find the IMU forward axis |
| `swap_model.sh` | Build + smoke-test + activate a new ONNX model |

Run them from anywhere; they resolve the repo root themselves.

## Operating

```bash
bash scripts/pipe2_status.sh          # health + counters
sudo systemctl stop pipe2             # free camera/GPS/IMU for tests
P2_CAM=file P2_VIDEO=/path/v.mp4 bash scripts/run_pipe2.sh   # offline video test
python3 tools/review_session.py       # HTML review page -> data/review/
cd data && python3 -m http.server 8000
```

Environment overrides (systemd drop-ins or shell): `P2_CAM` (`usb`/`csi`/`file`),
`P2_CAM_DEV`, `P2_CAM_W/H/FPS`, `P2_CAM_LAT_S`, `P2_CONF` (default 0.55),
`P2_CLASSES` (default `pothole`), `P2_MODEL_CFG`, `P2_GPS_DEV`, `P2_GPS_HZ`,
`P2_GPS_LAT_S`, `P2_MAX_HDOP`, `P2_MIN_SATS`, `P2_IMU_MAP`, `P2_SAVE_IMG`,
`P2_DATA`. Defaults live at the top of each module.

## Data layout

```
data/
  status.json                                  # live state (updated every 5 s)
  sessions/session_YYYYMMDD_HHMMSS/
    session.json
    batch_000001/
      detections.csv      # timestamp,track_id,class,confidence,x1..y2,
                          # lat,lon,gps_valid,speed,accel xyz,gyro xyz[,image]
      imu.csv             # timestamp,accel xyz,gyro xyz (100 Hz, car frame)
      batch_metadata.json # ids, states, clock offset, sha256, counts
      img/                # review JPEGs (one per new track, optional)
```

Batches rotate every 5 min or 20 MB. States: `OPEN` -> `READY_TO_UPLOAD` ->
`UPLOADING` -> `UPLOADED`, with `PENDING` (retry) / `RECOVERABLE` (crash
salvage) / `EMPTY`. The uploader (`pipe2/upload.py`) is dormant until a
backend API exists (`UPLOAD_ENABLED=1`, `P2_UPLOAD_URL`); it never deletes
before a server ACK.

## Tests

```bash
cd pipe2
python3 ts_check.py 20        # timestamp consistency (camera + IMU)
python3 acquire.py 15         # camera -> YOLO -> tracker smoke test
python3 recover.py            # boot repair (idempotent, safe any time)
```

`tools/fake_nmea.py` provides fake GPS on a pty for tests
(`P2_GPS_DEV=<pty>`); `tools/cam_latency.py` is the IMU tap test;
`tools/gps_rate_test.py` measures NMEA latency.

## Notes

- Only one process may read `/dev/ttyTHS1`; while the service runs use
  `scripts/gps_check.sh` (reads `status.json`), not the port directly.
- Time model: every stream is stamped on `CLOCK_MONOTONIC`; UTC = mono +
  offset, corrected by GPS UTC or an NTP step. A clock change rotates the
  batch and retro-corrects earlier unsynced batches (`*.orig` kept).
- Plan history: `docs/pipeline2_plan.md` · GPS wiring: `docs/gps_checklist.md`
  · working context / gotchas: `docs/context.md`.
