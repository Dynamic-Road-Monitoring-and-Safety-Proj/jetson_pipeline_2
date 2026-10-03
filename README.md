# jetson_pipeline_2 — Jetson Road Condition Detection

Continuous YOLO + tracker + IMU + GPS fusion on Jetson Nano, session/batch
organized, async upload with server ACK. **No video clips in v1.**

Full build plan: `docs/pipeline2_plan.md` (user spec 2026-10-01, adapted to
measured hardware). Source repo for Pipeline 2 (Pipeline 1 lives in
`../sadakvision_archi/` and stays untouched; only one pipeline runs at a time).
