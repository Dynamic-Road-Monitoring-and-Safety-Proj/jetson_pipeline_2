"""Shared helpers: data root, schemas, crash-safe JSON writes."""
import json
import os

DATA = os.environ.get("P2_DATA", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "data"))
DATA = os.path.abspath(DATA)

# detections.csv: one row = one detection with everything already fused
DET_HDR = ["timestamp", "track_id", "class", "confidence", "x1", "y1",
           "x2", "y2", "latitude", "longitude", "gps_valid", "speed_mps",
           "accel_x", "accel_y", "accel_z", "gyro_x", "gyro_y", "gyro_z",
           "image"]   # image: relative path inside the batch folder, or blank
IMU_HDR = ["timestamp", "accel_x", "accel_y", "accel_z",
           "gyro_x", "gyro_y", "gyro_z"]
DET_COLS = len(DET_HDR)   # 19 (18 before the image column existed)
DET_COLS_OLD = DET_COLS - 1
IMU_COLS = len(IMU_HDR)   # 7


def fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def atomic_json(path, obj):
    """Write JSON so a power cut leaves either the old or the new file."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(json.dumps(obj, indent=1, sort_keys=True))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(os.path.dirname(path))


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default
