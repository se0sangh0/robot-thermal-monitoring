"""
roi.py - ROI 설정 및 온도 통계 추출

config.json에서 ROI 좌표를 불러와 .npy 온도 행렬에서
해당 영역의 온도 통계값을 계산합니다.
"""

import os
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from ..config import (
    load_config,
    resolve_runtime_path,
    RoiConfig as AppRoiConfig,
    RoiEntry,
)
from ..logger import get_logger

_log = get_logger("analysis.roi")

# Thermal 이미지 vs .npy 해상도 차이 보정.  Import-time config loading would
# bypass the dashboard's strict startup gate, so use safe defaults until an
# actual analysis asks for the validated active settings.
DISPLAY_W = 640
DISPLAY_H = 480


def _display_dimensions() -> tuple[int, int]:
    cfg = load_config()
    return int(cfg.display.roi_display_width), int(cfg.display.roi_display_height)

# 하위 호환을 위한 wrapper
RoiConfig = AppRoiConfig


@dataclass
class RoiResult:
    roi_name: str = ""
    db_roi_id: int | None = None
    roi_thermal: np.ndarray = field(default_factory=lambda: np.zeros((1, 1)))
    max_temp: float = 0.0
    mean_temp: float = 0.0
    hot_temp_95: float = 0.0
    roi_bounds: tuple = (0, 0, 0, 0)  # (x1, y1, x2, y2) - thermal image 기준
    over_temp_pixels: int = 0       # 기준 온도 초과 픽셀 수
    max_hotspot_size: int = 0       # 가장 큰 초과 클러스터 크기 (connected component)
    hotspot_centroids: list = field(default_factory=list)  # [(x, y, temp), ...] in 640x480 좌표계
    min_temp: float | None = None


def load_roi_config() -> RoiConfig:
    """config.json 에서 ROI 설정 불러오기 (다중 ROI 지원)"""
    cfg = load_config()
    rois_list = []
    for entry in cfg.roi.rois:
        if isinstance(entry, dict):
            rois_list.append(entry)
        else:
            rois_list.append({
                "name": entry.name if hasattr(entry, 'name') else "ROI",
                "x1": entry.x1 if hasattr(entry, 'x1') else 0,
                "y1": entry.y1 if hasattr(entry, 'y1') else 0,
                "x2": entry.x2 if hasattr(entry, 'x2') else 640,
                "y2": entry.y2 if hasattr(entry, 'y2') else 480,
                "db_roi_id": (
                    entry.db_roi_id if hasattr(entry, "db_roi_id") else None
                ),
            })
    return RoiConfig(
        x1=cfg.roi.x1,
        y1=cfg.roi.y1,
        x2=cfg.roi.x2,
        y2=cfg.roi.y2,
        baseline_temp=cfg.roi.baseline_temp,
        warning_delta=cfg.roi.warning_delta,
        critical_delta=cfg.roi.critical_delta,
        rois=rois_list,
    )


def _scale_roi_to_npy(
    roi: RoiConfig, npy_shape: tuple, display_dimensions: tuple[int, int] | None = None
) -> tuple:
    """
    Thermal 이미지 좌표(640x480)를 .npy 행렬 좌표로 변환.
    .npy shape = (H, W) 이므로 (height, width) 순서에 주의.
    """
    npy_h, npy_w = npy_shape
    display_w, display_h = display_dimensions or _display_dimensions()
    scale_x = npy_w / display_w
    scale_y = npy_h / display_h

    nx1 = int(roi.x1 * scale_x)
    ny1 = int(roi.y1 * scale_y)
    nx2 = int(roi.x2 * scale_x)
    ny2 = int(roi.y2 * scale_y)

    nx1 = max(0, min(nx1, npy_w))
    ny1 = max(0, min(ny1, npy_h))
    nx2 = max(0, min(nx2, npy_w))
    ny2 = max(0, min(ny2, npy_h))

    return ny1, ny2, nx1, nx2  # numpy 슬라이싱 순서: y1:y2, x1:x2


def extract_roi_from_npy(
    npy_path: str, config: Optional[RoiConfig] = None, *,
    display_dimensions: tuple[int, int] | None = None,
) -> RoiResult:
    """
    .npy 파일에서 ROI 영역 온도 통계 추출.

    Args:
        npy_path: .npy 파일 경로
        config: ROI 설정 (None이면 roi_config.json 자동 로드)

    Returns:
        RoiResult (roi_thermal, max_temp, mean_temp, hot_temp_95, roi_bounds)
    """
    thermal = np.load(npy_path, allow_pickle=False)
    return extract_roi_from_array(thermal, config, display_dimensions=display_dimensions)


def extract_roi_from_array(
    thermal: np.ndarray, config: Optional[RoiConfig] = None, *,
    display_dimensions: tuple[int, int] | None = None,
) -> RoiResult:
    """Calculate one ROI using an already-read temperature frame."""
    if config is None:
        config = load_roi_config()
    thermal = np.asarray(thermal).astype(np.float32, copy=False)

    if thermal.ndim != 2:
        raise ValueError(f"Expected 2D thermal array, got shape {thermal.shape}")

    y1, y2, x1, x2 = _scale_roi_to_npy(config, thermal.shape, display_dimensions)

    if y2 <= y1 or x2 <= x1:
        raise ValueError(
            "ROI maps to zero temperature pixels: "
            f"({config.x1},{config.y1})-({config.x2},{config.y2})"
        )
    roi = thermal[y1:y2, x1:x2]

    finite_mask = np.isfinite(roi)
    valid = roi[finite_mask]
    if valid.size == 0:
        raise ValueError("ROI contains no finite temperature values")

    # 국소 발열 클러스터 분석
    # baseline + warning_delta 기준 초과 픽셀을 connected components로 그룹화
    over_threshold = config.baseline_temp + config.warning_delta
    hotspot_mask = finite_mask & (roi > over_threshold)
    over_pixels = int(np.sum(hotspot_mask))

    MIN_HOTSPOT = 3  # 노이즈 필터링: 3픽셀 이상만 실제 발열로 인정
    max_cluster = 0
    centroids = []

    if over_pixels > 0:
        hotspot_uint8 = hotspot_mask.astype(np.uint8)
        num_labels, labels, stats, centroids_raw = cv2.connectedComponentsWithStats(
            hotspot_uint8, connectivity=8
        )
        # stats[0]은 배경(label 0) 전체 영역이므로 제외
        if num_labels > 1:
            max_cluster = int(stats[1:, cv2.CC_STAT_AREA].max())

        # ROI 내부 좌표 -> thermal 이미지(640x480) 좌표로 변환
        display_w, display_h = display_dimensions or _display_dimensions()
        scale_back_x = display_w / thermal.shape[1]
        scale_back_y = display_h / thermal.shape[0]

        for label_id in range(1, num_labels):
            area = int(stats[label_id, cv2.CC_STAT_AREA])
            if area < MIN_HOTSPOT:
                continue
            cluster_mask = labels == label_id
            cluster_temps = roi[cluster_mask]
            cluster_max_temp = float(np.nanmax(cluster_temps))
            _log.debug("hotspot cluster #%d: area=%d max=%.1f°C", label_id, area, cluster_max_temp)

            cx, cy = centroids_raw[label_id]
            # ROI 오프셋 적용 후 thermal 이미지 좌표계로 변환
            if roi is not thermal:
                cx += x1
                cy += y1
            tx = round(cx * scale_back_x)
            ty = round(cy * scale_back_y)
            centroids.append((tx, ty, cluster_max_temp))

    return RoiResult(
        roi_thermal=roi,
        min_temp=float(np.min(valid)),
        max_temp=float(np.nanmax(valid)),
        mean_temp=float(np.nanmean(valid)),
        hot_temp_95=float(np.nanpercentile(valid, 95)),
        roi_bounds=(config.x1, config.y1, config.x2, config.y2),
        over_temp_pixels=over_pixels,
        max_hotspot_size=max_cluster,
        hotspot_centroids=centroids,
    )


def extract_all_rois_from_npy(
    npy_path: str, config: Optional[RoiConfig] = None, *,
    display_dimensions: tuple[int, int] | None = None,
) -> list[RoiResult]:
    """
    .npy 파일에서 모든 ROI 영역의 온도 통계를 추출.

    rois 리스트가 설정되어 있으면 각 영역별로 분석하고,
    없으면 기존 단일 ROI 방식으로 fallback.

    Args:
        npy_path: .npy 파일 경로
        config: ROI 설정 (None이면 자동 로드)

    Returns:
        RoiResult 리스트 (rois가 없으면 길이 1)
    """
    thermal = np.load(npy_path, allow_pickle=False)
    return extract_all_rois_from_array(thermal, config, display_dimensions=display_dimensions)


def extract_all_rois_from_array(
    thermal: np.ndarray, config: Optional[RoiConfig] = None, *,
    display_dimensions: tuple[int, int] | None = None,
) -> list[RoiResult]:
    """Calculate every configured ROI from one stable temperature frame."""
    if config is None:
        config = load_roi_config()

    rois = config.rois if config.rois else []
    if not rois:
        # 하위 호환: rois 리스트가 없으면 기존 단일 ROI 방식
        result = extract_roi_from_array(thermal, config, display_dimensions=display_dimensions)
        return [result]

    results = []
    for entry_data in rois:
        if isinstance(entry_data, dict):
            entry = RoiEntry(
                name=entry_data.get("name", "ROI"),
                x1=int(entry_data.get("x1", 0)),
                y1=int(entry_data.get("y1", 0)),
                x2=int(entry_data.get("x2", 640)),
                y2=int(entry_data.get("y2", 480)),
                db_roi_id=entry_data.get("db_roi_id"),
            )
        else:
            entry = entry_data

        single_config = RoiConfig(
            x1=entry.x1, y1=entry.y1, x2=entry.x2, y2=entry.y2,
            baseline_temp=config.baseline_temp,
            warning_delta=config.warning_delta,
            critical_delta=config.critical_delta,
        )
        result = extract_roi_from_array(thermal, single_config, display_dimensions=display_dimensions)
        result.roi_name = entry.name
        result.db_roi_id = entry.db_roi_id
        results.append(result)
    
    return results


def _get_roi_bounds_list(config: RoiConfig) -> list[tuple]:
    """설정에서 모든 ROI 박스 좌표 리스트를 추출."""
    if config.rois:
        return [(e.x1, e.y1, e.x2, e.y2) if not isinstance(e, dict)
                else (e.get("x1", 0), e.get("y1", 0), e.get("x2", 640), e.get("y2", 480))
                for e in config.rois]
    return [(config.x1, config.y1, config.x2, config.y2)]


def deduplicate_hotspot_centroids(hotspots: list[tuple], proximity_px: int = 5) -> list[tuple]:
    """가까운 핫스팟을 하나로 합치고 더 높은 온도를 유지한다."""
    unique_hotspots: list[tuple] = []
    for spot in hotspots:
        is_duplicate = False
        for idx, existing in enumerate(unique_hotspots):
            if abs(spot[0] - existing[0]) < proximity_px and abs(spot[1] - existing[1]) < proximity_px:
                if spot[2] > existing[2]:
                    unique_hotspots[idx] = spot
                is_duplicate = True
                break
        if not is_duplicate:
            unique_hotspots.append(spot)
    return unique_hotspots


def merge_roi_hotspot_centroids(roi_results: list[RoiResult], proximity_px: int = 5) -> list[tuple]:
    """여러 ROI의 핫스팟을 하나의 리스트로 합친 뒤 중복 제거한다."""
    all_hotspots: list[tuple] = []
    for roi_result in roi_results:
        all_hotspots.extend(roi_result.hotspot_centroids)
    return deduplicate_hotspot_centroids(all_hotspots, proximity_px=proximity_px)


# ------------------------------------------------------------
# 테스트
# ------------------------------------------------------------
if __name__ == "__main__":
    from .._encoding import setup_encoding
    setup_encoding()

    cfg = load_config()
    dataset_dir = str(resolve_runtime_path(cfg.paths.dataset_dir))

    print("=== ROI Test ===\n")
    config = load_roi_config()
    print(f"ROI bounds: ({config.x1}, {config.y1}) - ({config.x2}, {config.y2})")
    print(f"Baseline: {config.baseline_temp}C")
    print(f"Warning delta: {config.warning_delta}C")
    print(f"Critical delta: {config.critical_delta}C")

    if os.path.isdir(dataset_dir):
        npy_files = sorted(
            [f for f in os.listdir(dataset_dir) if f.endswith("_thermal.npy")]
        )
        if npy_files:
            npy_path = os.path.join(dataset_dir, npy_files[-1])
            print(f"\nTesting with: {npy_path}")
            result = extract_roi_from_npy(npy_path, config)
            print(f"  Max temp: {result.max_temp:.1f}C")
            print(f"  Mean temp: {result.mean_temp:.1f}C")
            print(f"  95th percentile: {result.hot_temp_95:.1f}C")
            print(f"  ROI shape: {result.roi_thermal.shape}")
            print(f"  Over-threshold pixels: {result.over_temp_pixels}")
            print(f"  Max hotspot cluster size: {result.max_hotspot_size}")
        else:
            print("\nNo .npy files found")
    else:
        print(f"\n'{dataset_dir}' directory not found")
