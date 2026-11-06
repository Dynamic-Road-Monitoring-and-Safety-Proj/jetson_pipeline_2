# jetson_pipeline_2 — road condition logger (Jetson Nano)

USB camera -> YOLO (TensorRT, conf 0.40, reports `garbage,pothole` (P2_CLASSES to change)) -> IoU tracker ->
fusion with GPS (interpolated) + MPU6050 IMU -> session/batch CSVs.
Starts at boot (systemd), restarts on crash/hang, new session per start.
Uploader is dormant (API undecided). Self-contained: engine in `models/`.

Run / operate (from `~/ILGC`):
- `sudo bash install_pipe2_service.sh` once, then `sudo systemctl start pipe2`
- `./pipe2_status.sh` health · `./gps_check.sh` antenna/fix · `./run_pipe2.sh` foreground test
- `journalctl -u pipe2 -f` logs · data in `data/sessions/session_*/batch_*/`

Time model: every stream is stamped on the Jetson monotonic clock and
matched only there; UTC = mono + offset, confirmed/corrected by GPS UTC.
Each batch's metadata stores offset + `utc_synced`; a clock change forces a
new batch. GPS position is interpolated between the two fixes bracketing
the frame time; no fix => `gps_valid=0`, blank lat/lon (never invented).

Modules (pipe2/): clock, gps, imu, cam, yolo, track, fuse, batch, recover,
upload (dormant), run_pipe2 (main), ts_check. tools/fake_nmea.py = fake GPS
on a pty for tests (`P2_GPS_DEV=<pty>`).
Plan history: docs/pipeline2_plan.md · GPS wiring: docs/gps_checklist.md
