# Pipeline 2 build plan (locked 2026-10-03, user decisions inline)

Source: user spec 2026-10-01 (§1–25). Adaptations to measured Jetson Nano
marked [ADAPT]. Nothing here changes Pipeline 1.

## Decisions already made
- GPS: columns exist in schema, EMPTY until module arrives (`gps_valid=0`).
- Uploader: build stub worker now (configurable endpoint), fix against real API later.
- Batches: 5 min OR 20 MB, whichever first. (20 MB rarely binds: 5 min IMU ≈
  1.5 MB + detections — effectively time-based. [ADAPT: keep as spec'd.])
- YOLO rate: spec ~12 FPS; measured end-to-end 9–17 FPS on Nano FP16 engine.
  [ADAPT: sample stream for ~10–12 FPS sustained; never block on sensors.]
- Camera now: Pi CSI IMX219 1080p30. USB cam later (dual capture). No clips ever in v1.
- Classes: all 4 (crack/garbage/manhole/pothole) — unlike Pipe 1 (crack out).
- Tracker: keep EVERY observation in v1 (server dedups into events later).
- Backend API: unknown → uploader posts one request per batch to a configurable
  URL, expects ACK, idempotent on `session_id + batch_id`. Wire real spec later.

## Reuse from Pipeline 1 (copy, don't import)
- `imu.py` 100 Hz logger → raw `imu.csv`, mono_ns clock (drop trigger/threshold).
- Engine `yolov11n_best` FP16 + `Tracker` (IoU) + letterbox-512 preprocess.
- Session folder pattern (`session_YYYYMMDD_HHMMSS` + `meta.json`).
- `run.sh` supervision pattern (start order, ordered Ctrl+C stop).

## New components
```
jetson_pipeline_2/
├── README.md
├── docs/pipeline2_plan.md   (this file)
├── AGENTS.md                (later: resume context, mirror archi style)
├── pipe2/
│   ├── acquire.py   # camera + YOLO + tracker @~12fps → detections w/ mono_ts
│   ├── imu.py       # 100 Hz raw log (ported, no trigger columns)
│   ├── gps.py       # reader iface; now: empty fix (gps_valid=0); later: NMEA
│   ├── fuse.py      # nearest IMU ±5ms + GPS interp/hold → fused rows
│   ├── batch.py     # 5min/20MB rotation, metadata, durable states
│   ├── upload.py    # stub worker: POST batch → ACK → mark; backoff; resume
│   └── recover.py   # boot scan: finalize + requeue PENDING/RECOVERABLE
└── data/            # git-ignored runtime (sessions → batches)
```

## Schemas (v1, GPS-empty until module)
`detections.csv`: timestamp,track_id,class,confidence,x1,y1,x2,y2,
latitude,longitude,gps_valid,accel_x,accel_y,accel_z,gyro_x,gyro_y,gyro_z
`imu.csv`: timestamp,accel_x,accel_y,accel_z,gyro_x,gyro_y,gyro_z (NO analytics)
`batch_metadata.json`: session_id,batch_id,start/end ts,status(+counts,sizes,
checksums,attempts later). States: OPEN/READY_TO_UPLOAD/UPLOADING/UPLOADED/
PENDING/RECOVERABLE. Sessions: ACTIVE/RECOVERY/COMPLETE.

## GPS rules (spec §7, kept)
YOLO never waits for GPS. Interpolate when bracketed; never invent (no 0,0);
bounded pending only; mapping-grade rows need valid fix. Now: all rows
`gps_valid=0`, empty lat/lon.

## Upload rules (spec §16–18, kept)
One request per batch (CSVs + metadata), explicit server ACK, idempotent
`session_id+batch_id`, offline queue + backoff, never delete before ACK,
single worker, never blocks acquisition.

## Recovery (spec §18–19, kept)
Boot: scan sessions → finalize interrupted batch (RECOVERABLE) → requeue
PENDING → start new session. fsync on finalize + periodic during OPEN.

## Phases (spec §23, kept)
1. Acquisition (camera/YOLO/tracker/IMU/GPS-iface) 2. Timestamp verify
3. Fusion 4. Sessions/batches 5. Upload stub 6. Recovery/power-loss tests
7. Server processing (separate, later).

## Later (explicitly NOT now)
USB cam alongside CSI, power-on systemd service, backend wiring, server
event-grouping, IMU analytics (severity/roughness — server side).
