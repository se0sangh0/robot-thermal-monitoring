"""Capture session setup and over-temperature probe, independent of the UI."""

from ..capture.capture import CaptureSession
from ..config import resolve_runtime_path


def create_capture_session(config_provider, *, on_log, on_status, on_elevated):
    """Create a session that reports each new warning-temperature transition.

    The provider is also read during each probe so saving thresholds while a
    session runs retains the same behaviour as the existing monitor.
    """
    cfg = config_provider()
    elevated_before = False

    def probe(max_temp: float) -> bool:
        nonlocal elevated_before
        current = config_provider()
        threshold = float(current.roi.baseline_temp) + float(current.roi.warning_delta)
        elevated = max_temp >= threshold
        if elevated and not elevated_before:
            on_elevated(max_temp, threshold)
        elevated_before = elevated
        return elevated

    return CaptureSession(
        cam_ip=cfg.camera.ip,
        mode=cfg.tools.mode,
        interval=float(cfg.camera.capture_interval_sec),
        probe_interval=float(cfg.camera.warning_interval_sec),
        save_dir=str(resolve_runtime_path(cfg.paths.dataset_dir)),
        log_callback=on_log,
        probe_callback=probe,
        status_callback=on_status,
        cfg=cfg,
    )
