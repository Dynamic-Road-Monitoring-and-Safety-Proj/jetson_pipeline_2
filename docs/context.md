# ILGC / Pipeline 2 — context for future sessions
Last updated: 2026-11-10. Repo: `~/ILGC/jetson_pipeline_2` (git; latest commit 10c4670 "IMU: remap to car frame").
Pipeline 1 lives in `~/ILGC/sadakvision_archi/` and is untouched; Pipeline 2 is self-contained (engine in `models/`).

## Goal
Jetson Nano in a car, powered from ignition (custom adapter, no other supply). From power-on to power-off it must
continuously: capture USB camera -> YOLO (potholes + garbage) -> fuse each detection with GPS lat/lon (interpolated),
speed and IMU -> write CSV batches with consistent UTC timestamps for later upload to a server (API not decided; uploader dormant).
Power can be cut at any moment; restart after crash must be automatic; each start = new session.

## Hardware (verified)
- Jetson Nano, Python **3.6.9** (no time_ns/monotonic_ns/dataclasses), 4 GB RAM (tight: pipeline ~1.2 GB; Chrome/Claude on-device caused swapping/hangs — user will SSH from laptop), SD card 235 GB.
- Camera: Logitech HD Webcam C615 on `/dev/video0`, MJPG 1280x720 via GStreamer (~15-29 fps depending on light/load). Pi CSI camera was removed 2026-10-05. A better USB camera comes later.
- IMU: MPU6050 @0x68 on `/dev/i2c-1`, configured ±8 g / ±500 dps / DLPF 94 Hz, read at 100 Hz. Mounting not decided yet (gravity currently on +X). User will mount rigidly above the Jetson.
- GPS: u-blox NEO-6M ("M6") on `/dev/ttyTHS1` (pins: TX->10, RX->8, 3V3->17, GND->9), 9600 8N1, small black ceramic patch antenna (ceramic side UP, needs sky; cold start took ~1 h at a window; HDOP gate 5).
  nvgetty was holding ttyTHS1 as a console — disabled (`systemctl disable nvgetty`; `mask` fails because the unit file is in /etc). udev rule `/etc/udev/rules.d/99-gps-uart.rules` gives `root:dialout 660`; the service also chgrp/chmods it on start.
- **No battery RTC**: boot clock = last recorded timestamp (can be hours off) until NTP (needs internet) or GPS corrects it.
- User has sudo but it needs a password: **I cannot run sudo; give the user the exact command.**

## Software layout (`pipe2/`)
clock.py (single mono time base, GPS/NTP-confirmed UTC offset, ntp_synced) · gps.py (NMEA RMC/GGA/GSV thread, interpolation, UBX 5 Hz config) ·
imu.py (self-healing 100 Hz) · cam.py (reader thread, newest frame + mono stamp, auto-reopen, P2_CAM_LAT_S) · yolo.py (TensorRT FP16, conf 0.40, P2_CLASSES) ·
track.py (IoU tracker) · fuse.py (pending queue until a GPS epoch after the detection time exists, then interpolate; IMU nearest ≤50 ms else blank) ·
batch.py (single writer thread, 5 min/20 MB rotation, fsync 2 s, atomic metadata, forced rotation + retro-correction of earlier batches on clock change) ·
recover.py (boot repair: torn lines, OPEN->RECOVERABLE, UPLOADING->PENDING, stale ACTIVE->INTERRUPTED) · upload.py (dormant stub) · run_pipe2.py (main, flock single instance, sd_notify watchdog, status.json every 5 s).
`tools/`: fake_nmea.py (fake GPS on a pty; `P2_GPS_DEV=<pty>`, `--skew`, `--void`, `--hz`), gps_monitor.py, gps_rate_test.py.
Scripts in `~/ILGC` (sudo ones self-elevate): `install_pipe2_service.sh`, `pipe2_status.sh`, `gps_check.sh` (live GPS from status.json), `run_pipe2.sh` (foreground test), `gps_5hz_enable.sh`, `imu_preview.sh` (live / `snap NAME`, car frame), `imu_forward.sh` (slide test, raw axes), `context.md`. Old Pipeline-1 scripts moved to `~/ILGC/old_scripts/` (run.sh etc.; do not use). `tools/cam_latency.py` = tap test (stop service first).
systemd drop-ins in `/etc/systemd/system/pipe2.service.d/`: `gps.conf` (P2_GPS_HZ=5, P2_GPS_LAT_S=0.060), `cam.conf` (P2_CAM_LAT_S=0.068).
Service: `pipe2.service` (Type=notify, Restart=always, WatchdogSec=90). Logs: `journalctl -u pipe2 -f`. Data: `jetson_pipeline_2/data/sessions/session_*/batch_*/` (git-ignored). Live state: `data/status.json`.

## CSV schemas
detections.csv (18 cols): timestamp(UTC epoch s, ms), track_id, class, confidence, x1,y1,x2,y2, latitude, longitude, gps_valid, speed_mps, accel_x,y,z (g), gyro_x,y,z (dps).
imu.csv (7 cols): timestamp, accel_x..z, gyro_x..z. IMU is in CAR frame since 2026-11-10 (x=fwd, y=left, z=up); older batches are raw sensor frame; metadata field `imu_frame`. Blank (never 0/invented) lat/lon/speed when gps_valid=0, blank IMU if no sample within 50 ms.
batch_metadata.json: status (OPEN/READY_TO_UPLOAD/RECOVERABLE/PENDING/UPLOADING/UPLOADED/EMPTY), mono_to_utc_offset_ns, utc_synced, clock_source, sha256, row counts, optional clock_correction (originals kept as *.orig).

## Time model (the core of "consistent lat/long")
Everything is stamped on CLOCK_MONOTONIC when received; matching only on that clock. UTC = mono + offset. Offset starts from the system clock, is
corrected by GPS UTC (3 agreeing RMC samples within 80 ms; afterwards fix epoch = RMC UTC − offset, immune to reader stalls) or by an NTP step
(only if timesyncd says synchronized). On any change the batch rotates and earlier unsynced batches of the session are shifted (idempotent, *.orig kept).
Calibrations: **GPS_LAT_S = 0.57 s** (NMEA RMC end vs true epoch at 9600/1 Hz; measured vs NTP 2026-11-06, result after fix: GPS clock − NTP = −11 ms).
**CAM_LAT_S = 0.068 s** (tap test 2026-11-10, +-0.006, ~1 frame at 15 fps; first noisy run gave 0.033, ignore). **GPS_LAT_S = 0.060 at 5 Hz/38400** (measured without a fix; GPS clock vs NTP -28 ms in one fix sample => real value maybe ~0.085; re-measure with a steady fix: stop service, `python3 tools/gps_rate_test.py 5 40`). Detections wait ≤2.5 s for a GPS epoch, so a power cut can lose ≤~2 s written + ≤2.5 s pending.

## Current settings / state
- MODEL (2026-11-17): `models/nanoC_best.engine` (YOLO11n, FP16, imgsz 640) configured by `models/model.json` (engine, imgsz, class ORDER pothole,crack,manhole,garbage). Old yolov11n engine deleted. Swap procedure: export ONNX on laptop (`yolo export ... imgsz=640 opset=12 simplify=True`), then `bash ~/ILGC/swap_model.sh x.onnx`. Smoke test 10.2 fps. Reported classes: `P2_CLASSES` default `garbage,pothole` (was garbage-only for a while; all-4 available: crack, garbage, manhole, pothole). Conf 0.40, no class priority yet (user wants pipeline working first).
- YOLO ~7-10 fps, camera 15-25 fps; no clips saved (v1).
- GPS real fix verified outdoors-at-window (6 sats, HDOP ~4). 14/14 detections had lat/lon/speed/IMU. Stationary wander ~2-40 m at window.
- HDOP gate `P2_MAX_HDOP=5` (rows beyond that get gps_valid=0).
- 5 Hz GPS: ENABLED 2026-11-10 (drop-in gps.conf: P2_GPS_HZ=5, LAT_S=0.060; GPS clock vs NTP was -28 ms in one sample, true latency maybe ~0.085, re-measure with steady fix). Camera latency P2_CAM_LAT_S=0.068 (tap test, +-0.006) in cam.conf drop-in. Earlier text: 5 Hz code + test written (UBX CFG-PRT 38400, CFG-RATE 200 ms, drop GLL/GSA/VTG, GSV 1/s), default stays `P2_GPS_HZ=1` until `sudo bash ~/ILGC/gps_5hz_enable.sh` passes on the real module; it then writes a systemd drop-in with `P2_GPS_HZ=5` and the measured `P2_GPS_LAT_S`.

## Open items (agreed 2026-11-10; goal = finish ONE complete end-to-end prototype on this Jetson, to be used as a template for other Jetsons)
Phase 1 (now):
1. 5 Hz GPS: user runs `sudo bash ~/ILGC/gps_5hz_enable.sh` with antenna at window + internet (NTP needed to measure latency). Code reviewed by Opus, fixes in commit c6f219d.
2. Camera latency: stop service, run `python3 tools/cam_latency.py` (IMU board in camera view, tap table ~8x), set `P2_CAM_LAT_S` (systemd drop-in). Script written, not yet run.
3. New YOLO model: user will supply a better YOLOv11n (same architecture, better metrics). Replace the current engine in `models/` (rebuild TensorRT FP16 engine on the Jetson), delete the old one, check classes/input size in yolo.py.
4. IMU orientation: DONE in code 2026-11-10 (restart service to apply): mount = sensor +X up, sensor +Z toward front (pin-name side), sensor Y = right. `P2_IMU_MAP="z,-y,x"` -> CSV IMU columns are now CAR frame: accel_x=forward, accel_y=left, accel_z=up (gyro same). Batches before this change are in raw sensor frame. TO VERIFY at drive test: accel_x positive when accelerating, level+still az~+1.0. Gyro bias (~-1 dps) not yet subtracted.
Phase 2: backend upload — user will give API/schema (follow the backend DB schema or extend it with our extra fields), enable upload.py, then drive test (interpolation at speed, 2.5 s pending, batch rotation, ignition-off recovery).
Phase 3 (do NOT forget, but LATER): SD-card space management — after a batch is confirmed uploaded, delete session/CSV data from the SD (224 GB will fill up eventually), only with proper confirmation (server checksum ack); housekeeping() currently only deletes UPLOADED batches when free disk < 2 GB.
Out of scope for this prototype (separate later work): newer JetPack, bigger models (RT-DETR, VLM), detector plugin interface, pothole class priority, better camera, CSI/USB dual capture, GPS backup battery / time-to-first-fix, CFG-NAV5 automotive mode.

## Status 2026-11-10
Done: 5 Hz GPS (running, 38400 baud, 5.0 Hz), camera latency, IMU car-frame remap (needs service restart to apply), Opus review of GPS code (fixes in c6f219d).
GPS fix is the weak point: indoors/window gave 3 sats, no fix; briefly got a fix (4 sats, HDOP 2.0, 30.633N 76.726E) then lost it (snr 27-29). Needs antenna outdoors/roof, ceramic up, 20 cm from Jetson. 3-sat 2D mode (CFG-NAV5 fixed altitude) was offered but NOT enabled: accuracy cost; can add behind a switch if wanted.
Waiting on user: new YOLOv11n model file + class names + input size (replace `models/yolov11n_best.engine`, rebuild TRT FP16 on Jetson, delete old, compare fps); backend API/DB schema; camera: optional `sudo apt install v4l-utils` to lock exposure for 30 fps (camera drops to 15 fps in dim light).
Decisions: goal = finish ONE end-to-end prototype on this Jetson as a template for other Jetsons. Newer JetPack, RT-DETR/VLM, detector plugin interface = separate later work. SD cleanup after confirmed upload = later (see open items Phase 3).

## Opus review #2 (2026-11-17) — fixed in code, service restart needed to apply
A1 double clock-correction (batch.py now shifts relative to ORIGINAL offset); A2 GPS UTC leap-second guard (if NTP synced and GPS UTC differs >0.5 s, NTP wins); A3 fix needs >=4 sats (P2_MIN_SATS); A4 IMU register reads are atomic I2C transactions; A5 camera stall reopens in-process (max 5, then exit); A6 per-class NMS; A7 swap_model.sh never overwrites/deletes the in-use engine; A8 gps probe uses monotonic; A9 P2_CLASSES trimmed.
Not done: leftover *.tmp/.orig from an interrupted batch correction not cleaned by recover.py (harmless).
## GPS time-to-first-fix (Opus findings, NOT yet implemented)
NEO-6M spec: cold 27 s, warm 27 s, hot 1 s. Our ~1 h cold fix = weak signal (snr 27-36), not the chip. Ranked: (1) active antenna on roof/away from Jetson USB3/EMI, aim snr>40, no metallised windshield; (2) backup battery/supercap on V_BCKP (check/replace the board's tiny cell; gives ~1 s hot start within 2-4 h); (3) self-assist from the Jetson: save AID-EPH/ALM/HUI/last position to data/gps_state.json, inject AID-INI/HUI/ALM(/EPH if <2 h) on connect (needs UBX binary parser in gps.py; never inject wrong time with tight accuracy); (4) AssistNow Online (internet+token, u-blox end-of-support 2026-05-31, NEO-6M support unconfirmed); (5) CFG-NAV5 automotive, 3D-only. AVOID: forced 2D/fixed altitude, looser HDOP gate, lower elevation mask.
Camera was NOT detected (no /dev/video0, not in lsusb) on 2026-11-17 19:33 — physical USB issue.

## Gotchas learned
- `pkill -f`/`pgrep -f` patterns match the calling shell's own command line — put tests in script files, track PIDs.
- Bash history expansion (`!sudo …`) mangled pasted commands; run commands one at a time.
- TensorRT engine load holds the GIL for seconds -> YOLO is loaded BEFORE sensor threads start (otherwise GPS timestamps stall).
- Old systemd: `timedatectl show -p … --value` unsupported; use `timedatectl status` (see clock.ntp_synced).
- Only one process may read ttyTHS1: while the service runs, use `~/ILGC/gps_check.sh` (reads status.json), not the port.
- Don't start a second pipeline instance (camera/memory); flock in `data/pipe2.lock` prevents duplicate service instances for the same data dir only (tests use P2_DATA elsewhere but still compete for the camera).
- `bash script.sh` without sudo broke root scripts (runuser) — scripts now self-elevate. I cannot run sudo (password needed): give exact commands.
- HDOP<5 does NOT mean a fix; position needs a solved fix (>=4 sats), watch `fix`/quality.
- Commits: user wants **no Co-Authored-By line**.

## Review images (added 2026-11-18)
Purpose: check the CSV by eye without video. One RAW 1280x720 JPEG (q80, ~150 KB) per NEW track.
- Saved in `batch_00000N/img/f<mono_ms>.jpg`; `detections.csv` has a 19th column `image` (relative path, blank if none). All rows of one frame share the same file. Boxes are NOT burned in (CSV x1..y2 are drawn by the review page); `P2_IMG_DRAW=1` burns them into a copy.
- Rules: new track id only, >=1.0 s between images (`P2_IMG_MIN_S`), >=2.0 s per class (`P2_IMG_CLASS_S`). Encoded inline in the main loop (~25 ms, only on saved frames). Paused if free disk < `P2_IMG_MIN_FREE_MB` (5000). Off: `P2_SAVE_IMG=0`.
- Atomic write (.tmp + fsync + rename) by the single writer thread; recover.py deletes `img/*.tmp` and accepts 18- or 19-col detections.csv. Metadata has `images`, `image_bytes`. status.json has an `images` block.
- Review: `python3 tools/review_session.py [session]` -> `data/review/<session>.html`; view with `cd data && python3 -m http.server 8000`.
- Lat/lon = car position, pothole is ~5-20 m ahead (accepted).
- TODO before upload: images may contain faces/plates -> keep local by default (uploader does NOT send img/ yet); blur before any upload. SD cleanup deletes whole batch folders so images go with them.
- Needs `sudo systemctl restart pipe2` to take effect.

## Pothole-only + video test (2026-11-18)
- Defaults now: `P2_CLASSES=pothole` (single label), `P2_CONF=0.55`. Other classes are ignored before argmax. Override by env/drop-in if needed.
- Review images are ON by default whenever the pipeline starts (service or manual).
- Test without camera (service must be stopped: `sudo systemctl stop pipe2`):
  `P2_CAM=file P2_VIDEO=/path/video.mp4 bash ~/ILGC/run_pipe2.sh`  (real-time playback, stops cleanly at the end; `P2_VIDEO_LOOP=1` to loop). No GPS/IMU-less issue: rows get gps_valid=0 without a fix.
  Then `python3 tools/review_session.py`. Restart service after: `sudo systemctl start pipe2`.

## Camera preview (2026-11-22)
- `bash ~/ILGC/cam_preview.sh` (plain view) or `--detect` (pothole boxes, same conf/class as pipeline). Needs the service stopped (`sudo systemctl stop pipe2`); q/Esc quits. Tool: tools/cam_preview.py.
- Camera-at-a-screen test plan: preview -> aim/focus -> `sudo systemctl daemon-reload && sudo systemctl restart pipe2` (loads pothole-only 0.55 + images) -> play pothole video on another device -> `python3 tools/review_session.py`. IMU/GPS columns ignored for this test.
