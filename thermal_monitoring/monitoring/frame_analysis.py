"""Select and analyze camera captures without depending on the dashboard."""

from pathlib import Path

from ..analysis.frame_service import process_pair
from ..config import resolve_runtime_path
from ..data.pairs import ensure_npy, latest_analysis_pair


def analyze_latest(cfg, state, state_lock, *, warning_mode: bool):
    pair = latest_analysis_pair(
        resolve_runtime_path(cfg.paths.dataset_dir),
        visual_mode=cfg.tools.mode == "both" and not warning_mode,
    )
    if not pair:
        return None
    return process_pair(pair, cfg=cfg, state=state, state_lock=state_lock, warning_mode=warning_mode)


def capture_and_analyze(capture, cfg, state, state_lock):
    thermal_path, visual_path = capture.capture_both_once()
    if not thermal_path:
        raise RuntimeError("새 열화상 이미지를 촬영하지 못했습니다.")
    if cfg.tools.mode == "both" and not visual_path:
        raise RuntimeError("새 가시광 이미지를 촬영하지 못했습니다.")
    thermal = Path(thermal_path)
    visual = Path(visual_path) if visual_path else None
    pair = {
        "base": thermal.stem,
        "thermal": thermal,
        "visual": visual,
        "npy": ensure_npy(thermal),
    }
    return process_pair(
        pair, cfg=cfg, state=state, state_lock=state_lock,
        warning_mode=bool(capture.warning_mode),
    )
