"""Thermal frame analysis and alarm result assembly independent of the UI."""

from copy import deepcopy
import hashlib
from io import BytesIO
import os
from pathlib import Path
import tempfile

import cv2
import numpy as np

from ..analysis.overlay import create_overlay, create_visual_roi_overlay
from ..analysis.roi import (
    extract_all_rois_from_array,
    _get_roi_bounds_list,
    merge_roi_hotspot_centroids,
)
from ..analysis.threshold import (
    MonitorState,
    Status,
    evaluate_rois_with_state,
    apply_roi_state_updates,
)
from ..config import resolve_runtime_path
from ..logger import get_logger
from ..data.pairs import capture_time_from_file
from ..data.metadata_format import capture_hashes, read_capture_bytes
from ..data.quality import assess_image_quality

_log = get_logger("analysis.frame_service")


def _write_overlay(path, image) -> str | None:
    """Atomically save the JPEG and return the hash of the bytes written."""
    temporary = None
    try:
        ok, encoded = cv2.imencode(".jpg", image)
        if not ok:
            return None
        encoded_bytes = encoded.tobytes()
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = stream.name
            stream.write(encoded_bytes)
        os.replace(temporary, path)
        temporary = None
        return hashlib.sha256(encoded_bytes).hexdigest()
    except (OSError, cv2.error):
        return None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _save_accepted_overlay(result: dict) -> None:
    """Save only an accepted frame; an I/O failure must not suppress its alarm."""
    result["overlay_path"] = None
    result["_overlay_file_sha256"] = None
    overlay_dir = Path(result["_overlay_runtime_paths"][1])
    try:
        overlay_dir.mkdir(parents=True, exist_ok=True)
        candidate = overlay_dir / f"{result['base']}_overlay.jpg"
        overlay_hash = _write_overlay(candidate, result["overlay"])
        if overlay_hash is not None:
            result["overlay_path"] = candidate
            result["_overlay_file_sha256"] = overlay_hash
        else:
            _log.warning("오버레이 파일을 저장하지 못했습니다: %s", candidate)
    except OSError:
        _log.warning("오버레이 폴더를 만들지 못했습니다: %s", overlay_dir, exc_info=True)


def process_pair(pair: dict, *, cfg, state: MonitorState, state_lock, warning_mode: bool) -> dict:
    # One frame must use one configuration even if the caller later edits its object.
    cfg = deepcopy(cfg)
    base = pair["base"]
    thermal = pair["thermal"]
    visual = pair["visual"]
    npy = pair["npy"]
    # Analysis and fingerprints must come from the exact same bytes. Reading
    # the files again for analysis would miss an ABA replacement of their data.
    thermal_bytes, npy_bytes, initial_hashes = read_capture_bytes(thermal, npy)
    captured_at = capture_time_from_file(base, thermal)
    thermal_img = cv2.imdecode(np.frombuffer(thermal_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if thermal_img is None:
        raise ValueError("thermal image cannot be decoded")
    visual_img = None
    visual_hash = None
    if visual and visual.exists():
        # OpenCV's filename-based reader fails on some Windows Unicode paths.
        try:
            visual_bytes = visual.read_bytes()
            if visual_bytes:
                visual_img = cv2.imdecode(np.frombuffer(visual_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
                if visual_img is not None:
                    visual_hash = hashlib.sha256(visual_bytes).hexdigest()
        except OSError:
            pass  # An unreadable visual frame follows the existing quality policy.
    visual_required = cfg.tools.mode == "both" and (visual_img is not None or not warning_mode)
    image_quality_ok, image_quality_reason = assess_image_quality(
        thermal_img, visual_img,
        visual_mode=visual_required,
    )

    roi_cfg = cfg.roi
    display_dimensions = (int(cfg.display.roi_display_width), int(cfg.display.roi_display_height))
    temperature_array = np.load(BytesIO(npy_bytes), allow_pickle=False)
    roi_results = extract_all_rois_from_array(
        temperature_array, roi_cfg, display_dimensions=display_dimensions,
    )
    hotspot_limits = (int(cfg.hotspot.min_size), int(cfg.hotspot.min_size_max))
    overlay_runtime_paths = (
        str(resolve_runtime_path(cfg.paths.homography_path)),
        str(resolve_runtime_path(cfg.paths.overlay_dir)),
        *display_dimensions,
    )

    with state_lock:
        state_snapshot = deepcopy(state)
    per_roi_statuses, worst, alarm = evaluate_rois_with_state(
        roi_results,
        baseline=roi_cfg.baseline_temp,
        warning_delta=roi_cfg.warning_delta,
        critical_delta=roi_cfg.critical_delta,
        state=state_snapshot,
        hotspot_limits=hotspot_limits,
    )
    # 알람 판정용 상태: 클러스터 게이트·히스테리시스를 반영한 API 결과.
    # 텔레그램/경고 전이는 이 값을 쓴다(표시용 status와 분리).
    alarm_status = worst["status"]
    roi_result = worst["roi"]
    overall_max_roi = max(roi_results, key=lambda rr: rr.max_temp)
    overall_max_temp = float(overall_max_roi.max_temp)
    # 화면 표시용 상태: raw 최대온도 기준(클러스터 무시). 작은 핫스팟도
    # 온도가 높으면 위험/경고로 표시하되, 실제 알람은 alarm_status로 판단.
    warning_temp = roi_cfg.baseline_temp + roi_cfg.warning_delta
    critical_temp = roi_cfg.baseline_temp + roi_cfg.critical_delta
    if overall_max_temp >= critical_temp:
        status = Status.CRITICAL
    elif overall_max_temp >= warning_temp:
        status = Status.WARNING
    else:
        status = Status.NORMAL

    merged_hotspots = merge_roi_hotspot_centroids(roi_results)

    visual_display_img = visual_img
    visual_projection_warning = None
    if visual_img is not None and thermal_img is not None:
        calibration_path = resolve_runtime_path(cfg.paths.homography_path)
        visual_display_img, visual_projection_warning = create_visual_roi_overlay(
            visual_img,
            [result.roi_bounds for result in roi_results],
            [result.roi_name or f"ROI-{index + 1}" for index, result in enumerate(roi_results)],
            [item["status"] for item in per_roi_statuses],
            calibration_path=str(calibration_path),
            thermal_size=(thermal_img.shape[1], thermal_img.shape[0]),
        )

    overlay = create_overlay(
        # This panel is explicitly the Thermal view. Passing the visual
        # path would make create_overlay use RGB as its background when a
        # Homography exists, duplicating the visible-image panel.
        str(thermal), "", roi_result.roi_bounds,
        roi_result.max_temp, roi_result.mean_temp, roi_result.hot_temp_95,
        status.value, hotspot_centroids=merged_hotspots,
        roi_bounds_list=_get_roi_bounds_list(roi_cfg),
        roi_names=[r.roi_name for r in roi_results] if len(roi_results) > 1 else None,
        runtime_paths=overlay_runtime_paths,
        thermal_image=thermal_img,
    )

    mean_difference = None
    if thermal_img is not None and visual_img is not None:
        thermal_small = cv2.resize(thermal_img, (160, 120))
        visual_small = cv2.resize(visual_img, (160, 120))
        mean_difference = float(cv2.absdiff(thermal_small, visual_small).mean())

    final_hashes = capture_hashes(thermal, npy)
    if initial_hashes != final_hashes:
        raise ValueError("capture files changed while analysis was running")

    return {
        "base": base, "overlay": overlay, "thermal_img": thermal_img,
        "visual_img": visual_display_img,
        "visual_raw_img": visual_img,
        "visual_projection_warning": visual_projection_warning,
        "max_temp": roi_result.max_temp, "mean_temp": roi_result.mean_temp,
        "min_temp": getattr(roi_result, "min_temp", None),
        "hot_temp_95": roi_result.hot_temp_95,
        "over_temp_pixels": getattr(roi_result, 'over_temp_pixels', 0),
        "max_hotspot_size": getattr(roi_result, 'max_hotspot_size', 0),
        "hotspot_count": len(merged_hotspots),
        "status": status, "alarm_status": alarm_status, "alarm": alarm,
        "_roi_alarm_statuses": {item["roi_name"] or "": item["status"] for item in per_roi_statuses},
        "measurement_status": alarm_status,
        "measurement_roi": roi_result,
        # Bind the identities to the same local configuration used for the
        # analysis. A later settings change must not rewrite this measurement.
        "camera_code": cfg.identity.camera_id,
        "robot_code": cfg.identity.robot_id,
        "_dataset_dir": str(resolve_runtime_path(cfg.paths.dataset_dir)),
        "_capture_file_hashes": final_hashes,
        "_visual_file_sha256": visual_hash,
        "_overlay_file_sha256": None,
        "_backend_destination": {
            "url": cfg.backend.url,
            "timeout_sec": cfg.backend.timeout_sec,
        },
        "overall_max_temp": overall_max_temp,
        "overall_max_roi_name": overall_max_roi.roi_name or "ROI-01",
        "overall_max_roi": overall_max_roi,
        "roi_bounds": roi_result.roi_bounds,
        "roi_results": roi_results,
        "_alarm_policy": {
            "baseline": roi_cfg.baseline_temp,
            "warning_delta": roi_cfg.warning_delta,
            "critical_delta": roi_cfg.critical_delta,
            "hotspot_limits": hotspot_limits,
        },
        "_overlay_runtime_paths": overlay_runtime_paths,
        "_overlay_bounds": _get_roi_bounds_list(roi_cfg),
        "_overlay_names": (
            [item.roi_name for item in roi_results] if len(roi_results) > 1 else None
        ),
        "roi_name": roi_result.roi_name,
        "captured_at": captured_at,
        "image_quality_ok": image_quality_ok,
        "image_quality_reason": image_quality_reason,
        "image_quality_mean_difference": mean_difference,
        "thermal_path": thermal,
        "visual_path": visual,
        "npy_path": npy,
        "overlay_path": None,
        "hotspots": merged_hotspots,
        "thermal_only_mode": (
            cfg.tools.mode == "both"
            and visual_img is None
            and not visual_required
        ),
    }

def commit_alarm_result(result: dict, *, state: MonitorState, state_lock) -> None:
    """Recheck the latest alarm state before committing a valid capture."""
    with state_lock:
        state_snapshot = deepcopy(state)
        per_roi, selected, do_alarm = evaluate_rois_with_state(
            result["roi_results"],
            state=state_snapshot,
            **result["_alarm_policy"],
        )
        roi = selected["roi"]
        result["_roi_alarm_statuses"] = {item["roi_name"] or "": item["status"] for item in per_roi}
        if roi is not result["measurement_roi"]:
            overlay = create_overlay(
                str(result["thermal_path"]), "", roi.roi_bounds,
                roi.max_temp, roi.mean_temp, roi.hot_temp_95,
                result["status"].value, hotspot_centroids=result["hotspots"],
                roi_bounds_list=result["_overlay_bounds"],
                roi_names=result["_overlay_names"],
                runtime_paths=result.get("_overlay_runtime_paths"),
                thermal_image=result["thermal_img"],
            )
            result["overlay"] = overlay
        result.update({
            "measurement_roi": roi,
            "roi_name": roi.roi_name,
            "roi_bounds": roi.roi_bounds,
            "max_temp": roi.max_temp,
            "mean_temp": roi.mean_temp,
            "min_temp": getattr(roi, "min_temp", None),
            "hot_temp_95": roi.hot_temp_95,
            "over_temp_pixels": roi.over_temp_pixels,
            "max_hotspot_size": roi.max_hotspot_size,
            "alarm_status": selected["status"],
            "measurement_status": selected["status"],
            "alarm": do_alarm,
        })
        alarm_results = []
        for item in per_roi:
            if not item["alarm"]:
                continue
            alarm_roi = item["roi"]
            if alarm_roi is roi:
                alarm_result = result
            else:
                alarm_result = dict(result)
                alarm_result.update({
                    "measurement_roi": alarm_roi,
                    "roi_name": alarm_roi.roi_name,
                    "roi_bounds": alarm_roi.roi_bounds,
                    "max_temp": alarm_roi.max_temp,
                    "mean_temp": alarm_roi.mean_temp,
                    "min_temp": getattr(alarm_roi, "min_temp", None),
                    "hot_temp_95": alarm_roi.hot_temp_95,
                    "over_temp_pixels": alarm_roi.over_temp_pixels,
                    "max_hotspot_size": alarm_roi.max_hotspot_size,
                    "alarm_status": item["status"],
                    "measurement_status": item["status"],
                    "alarm": True,
                    # The persisted overlay belongs to the representative ROI.
                    "overlay_path": None,
                    "_overlay_file_sha256": None,
                    "overlay": create_overlay(
                        str(result["thermal_path"]), "", alarm_roi.roi_bounds,
                        alarm_roi.max_temp, alarm_roi.mean_temp, alarm_roi.hot_temp_95,
                        result["status"].value, hotspot_centroids=result["hotspots"],
                        roi_bounds_list=result["_overlay_bounds"],
                        roi_names=result["_overlay_names"],
                        runtime_paths=result.get("_overlay_runtime_paths"),
                        thermal_image=result["thermal_img"],
                    ),
                })
            alarm_results.append(alarm_result)
        result["_additional_alarm_results"] = [item for item in alarm_results if item is not result]
        apply_roi_state_updates(state, per_roi)
        if result["status"] != Status.NORMAL and result.get("_overlay_runtime_paths") is not None:
            _save_accepted_overlay(result)

