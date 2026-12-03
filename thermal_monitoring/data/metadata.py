"""
metadata.py - CSV 메타데이터 생성 및 업데이트

정상 JPG-NPY 파일쌍을 기준으로 metadata.csv를 생성/업데이트합니다.
ROI 분석 + Threshold 판정 결과를 포함합니다.
이미 CSV에 있는 레코드는 건너뜁니다.

사용법 (import):
    from metadata import run_metadata
    result = run_metadata(log_callback=print)
"""

import csv
from io import BytesIO
import json
import os
from pathlib import Path

import numpy as np

from ..analysis.roi import load_roi_config, extract_all_rois_from_npy
from ..analysis.threshold import Status, evaluate_threshold
from ..config import load_config, resolve_runtime_path
from ..logger import get_logger
from .metadata_format import (
    CSV_HEADER, LEGACY_HEADER, LIVE_SOURCE, REANALYSIS_SOURCE, read_capture_bytes, row_hash,
)

_logger = get_logger("data.metadata")

class MetadataResult:
    def __init__(self):
        self.total_pairs = 0
        self.existing = 0
        self.new = 0
        self.failed_ids: list[str] = []
        self.errors: list[str] = []
        self.messages: list[str] = []


def _log(msg: str, log_callback=None, messages: list[str] | None = None):
    if log_callback:
        log_callback(msg)
    else:
        print(msg)
    if messages is not None:
        messages.append(msg)


# metadata.csv의 image_id 캐시: 매 주기 CSV 전체를 재파싱하는 부하를 피한다.
# 파일의 (mtime, size)가 바뀌면(외부 수정·정리 포함) 자동으로 무효화되어 재로딩한다.
_existing_ids_cache: dict[str, tuple[float, int, set[str]]] = {}


def _load_existing_ids(csv_path: str) -> set[str]:
    """CSV에서 기존 image_id 집합을 로드.

    (mtime, size) 기반 캐시로 변경이 없으면 stat 1회만으로 재읽기를 생략한다.
    """
    if not os.path.exists(csv_path):
        return set()
    try:
        st = os.stat(csv_path)
    except OSError:
        return set()
    cached = _existing_ids_cache.get(csv_path)
    if cached is not None and cached[0] == st.st_mtime and cached[1] == st.st_size:
        return cached[2]

    ids: set[str] = set()
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f, strict=True)
        header = next(reader, None)
        if header is None:
            return set()
        if header not in (CSV_HEADER, LEGACY_HEADER):
            raise ValueError("metadata.csv has an unsupported header")
        for row in reader:
            if not row:
                continue
            if len(row) != len(header) or not row[0].strip():
                raise ValueError("metadata.csv contains a malformed row")
            ids.add(row[0])
    _existing_ids_cache[csv_path] = (st.st_mtime, st.st_size, ids)
    return ids


def _current_header(csv_path: str) -> list[str]:
    """Do not change an old header or append under an unknown schema."""
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        return CSV_HEADER
    with open(csv_path, "r", encoding="utf-8", newline="") as stream:
        header = next(csv.reader(stream, strict=True), None)
    if header not in (CSV_HEADER, LEGACY_HEADER):
        raise ValueError("metadata.csv has an unsupported header")
    return header


def _extended_row(row: list, source: str, snapshot: str) -> list:
    values = [str(value) for value in row] + [source, snapshot]
    return values + [row_hash(values)]


def _status_value(value) -> str:
    status = getattr(value, "value", value)
    if status not in {"Normal", "Warning", "Critical"}:
        raise ValueError("invalid live analysis status")
    return status


def record_live_metadata(result: dict, *, log_callback=None) -> MetadataResult:
    """Record one accepted frame using its actual analysis snapshot.

    Call only after the monitoring owner has checked capture freshness,
    session and quality. Existing IDs are never upgraded or rewritten.
    Legacy CSV files lack provenance columns and must be kept unchanged.
    """
    recorded = MetadataResult()
    if not result.get("image_quality_ok"):
        raise ValueError("live metadata requires a quality-approved frame")
    root = Path(result["_dataset_dir"]).resolve()
    thermal = Path(result["thermal_path"]).resolve()
    npy = Path(result["npy_path"]).resolve()
    base = str(result["base"])
    if (not root.is_dir() or not base or Path(base).name != base
            or not thermal.is_relative_to(root) or not npy.is_relative_to(root)
            or thermal.parent != npy.parent or thermal.name != f"{base}.jpg"
            or npy.name != f"{base}_thermal.npy" or not thermal.is_file() or not npy.is_file()):
        raise ValueError("live metadata paths do not identify one local capture pair")
    policy = result["_alarm_policy"]
    rois = result["roi_results"]
    selected = result["measurement_roi"]
    expected_hashes = result.get("_capture_file_hashes")
    if not isinstance(expected_hashes, dict) or set(expected_hashes) != {"thermal_jpg", "thermal_npy"}:
        raise ValueError("live capture does not include verified file fingerprints")
    if not rois or not any(selected is roi for roi in rois):
        raise ValueError("live analysis ROI results are unavailable")
    status_values = [_status_value(result["status"]), _status_value(result["alarm_status"])]
    status_values.extend(_status_value(value) for value in result.get("_roi_alarm_statuses", {}).values())
    rank = {"Normal": 0, "Warning": 1, "Critical": 2}
    level = max(status_values, key=rank.__getitem__)
    snapshot = json.dumps({
        "camera_code": result["camera_code"],
        "robot_code": result["robot_code"],
        "selected_roi": selected.roi_name or "ROI-01",
        "roi_bounds": list(selected.roi_bounds),
        "rois": [{"name": roi.roi_name or "ROI-01", "bounds": list(roi.roi_bounds)} for roi in rois],
        "policy": policy,
        "capture_hashes": expected_hashes,
    }, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    _thermal_bytes, npy_bytes, current_hashes = read_capture_bytes(thermal, npy)
    if current_hashes != expected_hashes:
        raise ValueError("capture files changed after analysis; metadata not recorded")
    array = np.load(BytesIO(npy_bytes), allow_pickle=False)
    finite = array[np.isfinite(array)]
    if array.ndim != 2 or finite.size == 0:
        raise ValueError("live temperature data contains no finite 2D values")
    ambient = round(float(np.percentile(finite, 10)), 2)
    hotspot_temp = round(float(selected.max_temp), 2)
    if selected.hotspot_centroids:
        hotspot_temp = round(max(float(point[2]) for point in selected.hotspot_centroids), 2)
    captured_at = result.get("captured_at")
    timestamp = captured_at.strftime("%Y%m%d%H%M%S") if captured_at else base[:14]
    row = [
        base, timestamp, result["camera_code"], result["robot_code"],
        os.path.relpath(thermal, root), os.path.relpath(npy, root),
        round(float(selected.min_temp), 2), round(float(selected.max_temp), 2),
        round(float(selected.mean_temp), 2), hotspot_temp, ambient,
        round(hotspot_temp - ambient, 2), level,
    ]
    csv_path = str(root / "metadata.csv")
    header = _current_header(csv_path)
    if header != CSV_HEADER:
        raise ValueError("legacy metadata.csv has no provenance columns; use a new dataset")
    existing = _load_existing_ids(csv_path)
    if base in existing:
        recorded.existing = 1
        return recorded
    write_header = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0
    with open(csv_path, "a", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        if write_header:
            writer.writerow(header)
        writer.writerow(_extended_row(row, LIVE_SOURCE, snapshot))
    existing.add(base)
    stat_result = os.stat(csv_path)
    _existing_ids_cache[csv_path] = (stat_result.st_mtime, stat_result.st_size, existing)
    recorded.total_pairs = 1
    recorded.new = 1
    _log(f"Recorded live metadata: {base}", log_callback, recorded.messages)
    return recorded


def _metadata_row(base, jpg_path, npy_path, save_dir, cfg, roi_config):
    thermal = np.load(npy_path)
    roi_results = extract_all_rois_from_npy(npy_path, roi_config)
    statuses = []
    for current_roi in roi_results:
        status = evaluate_threshold(
            current_roi.hot_temp_95,
            current_roi.max_temp,
            roi_config.baseline_temp,
            roi_config.warning_delta,
            roi_config.critical_delta,
            max_hotspot_size=current_roi.max_hotspot_size,
        )
        statuses.append((current_roi, status))
    rank = {Status.NORMAL: 0, Status.WARNING: 1, Status.CRITICAL: 2}
    roi_result, alarm_status = max(
        statuses,
        key=lambda item: (rank[item[1]], item[0].hot_temp_95),
    )

    # Preserve images displayed as abnormal even when the cluster gate blocks an alarm.
    overall_max = max(current_roi.max_temp for current_roi in roi_results)
    if overall_max >= roi_config.baseline_temp + roi_config.critical_delta:
        alarm_status = Status.CRITICAL
    elif (
        overall_max >= roi_config.baseline_temp + roi_config.warning_delta
        and alarm_status == Status.NORMAL
    ):
        alarm_status = Status.WARNING

    hotspot_temp = round(roi_result.max_temp, 2)
    if roi_result.hotspot_centroids:
        hotspot_temp = round(max(c[2] for c in roi_result.hotspot_centroids), 2)
    ambient = round(float(np.percentile(thermal[np.isfinite(thermal)], 10)), 2)
    delta_temp = round(hotspot_temp - ambient, 2)
    return [
        base,
        base[:14],
        cfg.identity.camera_id,
        cfg.identity.robot_id,
        os.path.relpath(jpg_path, save_dir),
        os.path.relpath(npy_path, save_dir),
        round(roi_result.min_temp, 2),
        round(float(roi_result.max_temp), 2),
        round(float(roi_result.mean_temp), 2),
        hotspot_temp,
        ambient,
        delta_temp,
        alarm_status.value,
    ]


def run_metadata(
    save_dir: str | None = None,
    log_callback=None,
) -> MetadataResult:
    result = MetadataResult()

    if save_dir is None:
        save_dir = str(resolve_runtime_path(load_config().paths.dataset_dir))

    if not os.path.isdir(save_dir):
        _log(f"'{save_dir}' folder not found.", log_callback, result.messages)
        return result

    cfg = load_config()

    roi_config = load_roi_config()

    jpgs: dict[str, str] = {}
    npys: dict[str, str] = {}
    for root, _dirs, files in os.walk(save_dir):
        for name in files:
            full = os.path.join(root, name)
            if name.endswith("_thermal.npy"):
                npys[name.replace("_thermal.npy", "")] = full
            elif (name.endswith(".jpg")
                    and "_visual" not in name
                    and "_overlay" not in name):
                jpgs[name.replace(".jpg", "")] = full
    paired = sorted(set(jpgs.keys()) & set(npys.keys()))

    csv_path = os.path.join(save_dir, "metadata.csv")
    existing_ids = _load_existing_ids(csv_path)

    new_ids = sorted(set(paired) - existing_ids)

    result.total_pairs = len(paired)
    result.existing = len(existing_ids)
    _log(f"Pairs: {result.total_pairs}  Existing: {result.existing}  "
         f"Candidates: {len(new_ids)}", log_callback, result.messages)

    if not new_ids:
        _log("No new records to add.", log_callback, result.messages)
        return result

    header = _current_header(csv_path)
    write_header = not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0

    written_ids: set[str] = set()
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(header)

        for base in new_ids:
            try:
                row = _metadata_row(base, jpgs[base], npys[base], save_dir, cfg, roi_config)
            except Exception as exc:
                error = f"Metadata failed for {base}: {type(exc).__name__}: {exc}"
                result.failed_ids.append(base)
                result.errors.append(error)
                _logger.warning("%s", error)
                _log(error, log_callback, result.messages)
                continue
            # A historical reanalysis does not prove the capture-time policy.
            # It remains useful for browsing but is never a cleanup authority.
            if header == CSV_HEADER:
                row = _extended_row(row, REANALYSIS_SOURCE, "")
            writer.writerow(row)
            written_ids.add(base)

        result.new = len(written_ids)
        _log(f"Added {result.new} records.", log_callback, result.messages)

    # 방금 append한 레코드를 캐시에 반영 → 다음 주기는 stat 1회로 캐시 히트
    existing_ids.update(written_ids)
    try:
        st = os.stat(csv_path)
        _existing_ids_cache[csv_path] = (st.st_mtime, st.st_size, existing_ids)
    except OSError:
        _existing_ids_cache.pop(csv_path, None)

    return result


if __name__ == "__main__":
    run_metadata()
