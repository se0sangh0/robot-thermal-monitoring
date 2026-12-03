"""Shared metadata column names and integrity check for cleanup provenance."""

import hashlib
import json

LEGACY_HEADER = [
    "image_id", "timestamp", "camera_id", "robot_id", "image_path", "thermal_path",
    "min_temp", "max_temp", "mean_temp", "hotspot_temp", "ambient_temp", "delta_temp",
    "alarm_level",
]
CSV_HEADER = LEGACY_HEADER + ["analysis_source", "analysis_snapshot", "row_sha256"]
LIVE_SOURCE = "live_analysis_v1"
REANALYSIS_SOURCE = "reanalysis_v1"


def row_hash(row):
    """Hash the exact CSV values other than the hash itself, in fixed order."""
    encoded = json.dumps([str(value) for value in row], ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_hashes(thermal_path, npy_path):
    """Bind both files to the same bytes that analysis or cleanup inspected."""
    return {"thermal_jpg": file_hash(thermal_path), "thermal_npy": file_hash(npy_path)}


def read_capture_bytes(thermal_path, npy_path):
    """Read each capture once so its analysis and fingerprint use identical bytes."""
    with open(thermal_path, "rb") as stream:
        thermal_bytes = stream.read()
    with open(npy_path, "rb") as stream:
        npy_bytes = stream.read()
    hashes = {
        "thermal_jpg": hashlib.sha256(thermal_bytes).hexdigest(),
        "thermal_npy": hashlib.sha256(npy_bytes).hexdigest(),
    }
    return thermal_bytes, npy_bytes, hashes
