"""촬영 이미지 한 쌍의 ROI 온도 분석.

분석 Worker 스레드에서 실행되며 Tk 위젯은 다루지 않는다. 전달받은
``MonitorState``는 이번 분석 결과로 갱신된다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import cv2

from ..analysis.overlay import create_overlay, create_visual_roi_overlay
from ..analysis.roi import (
    _get_roi_bounds_list,
    extract_all_rois_from_npy,
    load_roi_config,
    merge_roi_hotspot_centroids,
)
from ..analysis.threshold import (
    MonitorState,
    Status,
    apply_roi_state_updates,
    evaluate_rois_with_state,
)
from ..config import resolve_runtime_path
from ..data.pairs import capture_time_from_file
from ..data.quality import assess_image_quality

QUALITY_COMPARE_SIZE = (160, 120)


def visual_required_for_quality(tools_mode: str, visual_img, warning_mode: bool) -> bool:
    """Require visual frames except during the intentional thermal-only warning mode."""
    if tools_mode != "both":
        return False
    if visual_img is not None:
        return True
    return not warning_mode


def display_status_for_temperature(
    max_temp: float,
    warning_temp: float,
    critical_temp: float,
) -> Status:
    """화면 표시용 상태: 클러스터 조건 없이 최대 온도만으로 판정한다."""
    if max_temp >= critical_temp:
        return Status.CRITICAL
    if max_temp >= warning_temp:
        return Status.WARNING
    return Status.NORMAL


def _read_visual_image(visual: Optional[Path]):
    if visual and visual.exists():
        return cv2.imread(str(visual))
    return None


def _create_visual_display(cfg, visual_img, thermal_img, roi_results, per_roi_statuses):
    """가시광 영상에 ROI를 투영한다. 투영할 수 없으면 원본과 경고 문구를 반환한다."""
    if visual_img is None or thermal_img is None:
        return visual_img, None
    calibration_path = resolve_runtime_path(cfg.paths.homography_path)
    roi_names = []
    for index, result in enumerate(roi_results):
        roi_names.append(result.roi_name or f"ROI-{index + 1}")
    return create_visual_roi_overlay(
        visual_img,
        [result.roi_bounds for result in roi_results],
        roi_names,
        [item["status"] for item in per_roi_statuses],
        calibration_path=str(calibration_path),
        thermal_size=(thermal_img.shape[1], thermal_img.shape[0]),
    )


def _save_abnormal_overlay(overlay_dir: str, base: str, overlay) -> Optional[Path]:
    overlay_root = Path(overlay_dir)
    overlay_root.mkdir(parents=True, exist_ok=True)
    candidate = overlay_root / f"{base}_overlay.jpg"
    if cv2.imwrite(str(candidate), overlay):
        return candidate
    return None


def _mean_image_difference(thermal_img, visual_img) -> Optional[float]:
    if thermal_img is None or visual_img is None:
        return None
    thermal_small = cv2.resize(thermal_img, QUALITY_COMPARE_SIZE)
    visual_small = cv2.resize(visual_img, QUALITY_COMPARE_SIZE)
    return float(cv2.absdiff(thermal_small, visual_small).mean())


def analyze_capture_pair(
    pair: dict,
    *,
    cfg,
    state: MonitorState,
    visual_required: Callable[[object], bool],
) -> dict:
    """Thermal/Visual/NPY 한 쌍을 분석해 화면 갱신에 필요한 값을 모두 반환한다."""
    base = pair["base"]
    thermal = pair["thermal"]
    visual = pair["visual"]
    npy = pair["npy"]
    captured_at = capture_time_from_file(base, thermal)
    thermal_img = cv2.imread(str(thermal))
    visual_img = _read_visual_image(visual)
    visual_is_required = visual_required(visual_img)
    image_quality_ok, image_quality_reason = assess_image_quality(
        thermal_img,
        visual_img,
        visual_mode=visual_is_required,
    )

    roi_cfg = load_roi_config()
    roi_results = extract_all_rois_from_npy(str(npy), roi_cfg)

    per_roi_statuses, worst, alarm = evaluate_rois_with_state(
        roi_results,
        baseline=roi_cfg.baseline_temp,
        warning_delta=roi_cfg.warning_delta,
        critical_delta=roi_cfg.critical_delta,
        state=state,
    )
    # 알람 판정용 상태: 클러스터 게이트·히스테리시스를 반영한 API 결과.
    # 텔레그램/경고 전이는 이 값을 쓴다(표시용 status와 분리).
    alarm_status = worst["status"]
    roi_result = worst["roi"]
    overall_max_roi = max(roi_results, key=lambda rr: rr.max_temp)
    overall_max_temp = float(overall_max_roi.max_temp)
    # 화면 표시용 상태: raw 최대온도 기준(클러스터 무시). 작은 핫스팟도
    # 온도가 높으면 위험/경고로 표시하되, 실제 알람은 alarm_status로 판단.
    status = display_status_for_temperature(
        overall_max_temp,
        warning_temp=roi_cfg.baseline_temp + roi_cfg.warning_delta,
        critical_temp=roi_cfg.baseline_temp + roi_cfg.critical_delta,
    )

    apply_roi_state_updates(state, per_roi_statuses)

    # 전역 최악 상태 갱신
    state.status = status

    merged_hotspots = merge_roi_hotspot_centroids(roi_results)

    visual_display_img, visual_projection_warning = _create_visual_display(
        cfg,
        visual_img,
        thermal_img,
        roi_results,
        per_roi_statuses,
    )

    if len(roi_results) > 1:
        overlay_roi_names = [r.roi_name for r in roi_results]
    else:
        overlay_roi_names = None
    overlay = create_overlay(
        # This panel is explicitly the Thermal view. Passing the visual
        # path would make create_overlay use RGB as its background when a
        # Homography exists, duplicating the visible-image panel.
        str(thermal),
        "",
        roi_result.roi_bounds,
        roi_result.max_temp,
        roi_result.mean_temp,
        roi_result.hot_temp_95,
        status.value,
        hotspot_centroids=merged_hotspots,
        roi_bounds_list=_get_roi_bounds_list(roi_cfg),
        roi_names=overlay_roi_names,
    )

    overlay_path = None
    if status != Status.NORMAL:
        overlay_path = _save_abnormal_overlay(cfg.paths.overlay_dir, base, overlay)

    thermal_only_mode = (
        cfg.tools.mode == "both"
        and visual_img is None
        and not visual_is_required
    )
    return {
        "base": base,
        "overlay": overlay,
        "thermal_img": thermal_img,
        "visual_img": visual_display_img,
        "visual_raw_img": visual_img,
        "visual_projection_warning": visual_projection_warning,
        "max_temp": roi_result.max_temp,
        "mean_temp": roi_result.mean_temp,
        "min_temp": getattr(roi_result, "min_temp", roi_result.max_temp),
        "hot_temp_95": roi_result.hot_temp_95,
        "over_temp_pixels": getattr(roi_result, "over_temp_pixels", 0),
        "max_hotspot_size": getattr(roi_result, "max_hotspot_size", 0),
        "hotspot_count": len(merged_hotspots),
        "status": status,
        "alarm_status": alarm_status,
        "alarm": alarm,
        "measurement_status": alarm_status,
        "measurement_roi": roi_result,
        "overall_max_temp": overall_max_temp,
        "overall_max_roi_name": overall_max_roi.roi_name or "ROI-01",
        "overall_max_roi": overall_max_roi,
        "roi_bounds": roi_result.roi_bounds,
        "roi_results": roi_results,
        "roi_name": roi_result.roi_name,
        "captured_at": captured_at,
        "image_quality_ok": image_quality_ok,
        "image_quality_reason": image_quality_reason,
        "image_quality_mean_difference": _mean_image_difference(thermal_img, visual_img),
        "thermal_path": thermal,
        "visual_path": visual,
        "npy_path": npy,
        "overlay_path": overlay_path,
        "hotspots": merged_hotspots,
        "thermal_only_mode": thermal_only_mode,
    }
