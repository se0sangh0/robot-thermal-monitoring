"""Persist analysis measurements without depending on the dashboard or Tk."""

from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
import requests

from ..analysis.threshold import Status
from ..config import bounded_backend_timeout
from ..logger import get_logger

_log = get_logger("tools.measurement_recorder")


class MeasurementRecorder:
    """Send one measurement; callers provide configuration and result callbacks."""

    def __init__(self, *, get_config, metrics, record_api_result,
                 op_log, trace, on_link):
        self._get_config = get_config
        self._metrics = metrics
        self._record_api_result = record_api_result
        self._op_log = op_log
        self._trace = trace
        self._on_link = on_link

    @staticmethod
    def _file_payload(file_type: str, path_value) -> dict | None:
        if not path_value:
            return None
        path = Path(path_value)
        if not path.is_file():
            return None
        width = height = None
        digest = hashlib.sha256()
        size = 0
        if path.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            # Decode and fingerprint the same bytes. Python's filesystem API
            # supports Windows Unicode paths that cv2.imread can fail to open.
            image_bytes = path.read_bytes()
            digest.update(image_bytes)
            size = len(image_bytes)
            try:
                image = (
                    cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if image_bytes else None
                )
            except (ValueError, cv2.error):
                image = None
            if image is not None:
                height, width = image.shape[:2]
        else:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
                    size += len(chunk)
        return {
            "file_type": file_type,
            "storage_path": str(path.resolve()),
            "width": width,
            "height": height,
            "size_bytes": size,
            "checksum_sha256": digest.hexdigest(),
        }

    def post_measurement(self, result: dict) -> None:
        """측정값을 POST /api/measurements 로 전송 (백그라운드 스레드)."""
        backend_event = result.get("_backend_posted_event")

        try:
            cfg = deepcopy(self._get_config())
            if not cfg.backend.enabled:
                return
            destination = result["_backend_destination"]

            measurement_status = result.get(
                "measurement_status",
                result.get("alarm_status", result["status"]),
            )
            status_value = (
                measurement_status.value.lower()
                if isinstance(measurement_status, Status)
                else str(measurement_status).lower()
            )
            do_alarm = bool(result.get("alarm", False))

            files = []
            for file_type, key in (
                ("thermal_jpg", "thermal_path"),
                ("visual_jpg", "visual_path"),
                ("thermal_npy", "npy_path"),
                ("overlay", "overlay_path"),
            ):
                path_value = result.get(key)
                try:
                    item = self._file_payload(file_type, path_value)
                except (OSError, ValueError) as exc:
                    _log.warning("measurement file unavailable: %s (%s)", file_type, type(exc).__name__)
                    continue
                if item is None:
                    if path_value:
                        _log.warning("measurement file unavailable: %s", file_type)
                    continue
                if file_type in {"thermal_jpg", "thermal_npy"}:
                    fingerprints = result.get("_capture_file_hashes")
                    expected_hash = fingerprints.get(file_type) if isinstance(fingerprints, dict) else None
                else:
                    fingerprint_key = "_visual_file_sha256" if file_type == "visual_jpg" else "_overlay_file_sha256"
                    expected_hash = result.get(fingerprint_key)
                if not expected_hash or item["checksum_sha256"] != expected_hash:
                    _log.warning("measurement file changed or is unverified: %s", file_type)
                    continue
                files.append(item)

            thermal_shape = getattr(result.get("thermal_img"), "shape", None)
            visual_shape = getattr(result.get("visual_img"), "shape", None)
            quality_ok = bool(result.get("image_quality_ok", False))

            self._trace(
                "post_measurement: do_alarm=%s base=%s status=%s",
                do_alarm, result.get("base", "?"), status_value,
            )

            payload = {
                "camera_code": result["camera_code"],
                "robot_code": result["robot_code"],
                "roi_name": result.get("roi_name") or "ROI-01",
                "roi_bounds": list(result["roi_bounds"]),
                "policy": result["_alarm_policy"],
                "capture_key": result.get("base"),
                "max_temp": result["max_temp"],
                "trend_max_temp": result.get("overall_max_temp", result["max_temp"]),
                "min_temp": result.get("min_temp", 0.0),
                "mean_temp": result["mean_temp"],
                "percentile_95_temp": result["hot_temp_95"],
                "over_temp_pixels": result.get("over_temp_pixels", 0),
                "max_hotspot_size": result.get("max_hotspot_size", 0),
                "status": status_value,
                "algorithm_version": "v2.0",
                "do_alarm": do_alarm,
                "alarm_message": (
                    f"{result['max_temp']:.1f}°C · "
                    f"{status_value}"
                ),
                "captured_at": (
                    result["captured_at"].isoformat()
                    if result.get("captured_at") is not None else None
                ),
                "capture_mode": (
                    "warning" if status_value in {"warning", "critical"} else "normal"
                ),
                "thermal_status": "success" if result.get("thermal_path") else "failed",
                "visual_status": "success" if result.get("visual_path") else "skipped",
                "pair_status": "complete" if quality_ok else "invalid",
                "files": files,
                "hotspots": [
                    {
                        "center_x": max(0, int(point[0])),
                        "center_y": max(0, int(point[1])),
                        "max_temp": float(point[2]),
                        "area_pixels": None,
                    }
                    for point in result.get("hotspots", [])
                ],
                "image_quality": {
                    "is_valid": quality_ok,
                    "reason_code": "valid" if quality_ok else "invalid_pair",
                    "reason_message": result.get("image_quality_reason"),
                    "thermal_width": thermal_shape[1] if thermal_shape else None,
                    "thermal_height": thermal_shape[0] if thermal_shape else None,
                    "visual_width": visual_shape[1] if visual_shape else None,
                    "visual_height": visual_shape[0] if visual_shape else None,
                    "mean_difference": result.get("image_quality_mean_difference"),
                },
            }
            measurement_url = (
                f"{destination['url'].rstrip('/')}/api/measurements"
            )
            resp = requests.post(
                measurement_url,
                json=payload,
                timeout=bounded_backend_timeout(destination["timeout_sec"]),
            )
            data = resp.json() if resp.status_code == 200 else {}
            if not isinstance(data, dict):
                data = {}
            if resp.status_code == 200:
                if data.get("status") == "created":
                    alert_id = data.get("alert_id")
                    result["alert_id"] = alert_id
                    link = result.get("_backend_link")
                    if isinstance(link, dict):
                        link["alert_id"] = alert_id
                    if do_alarm and alert_id is None:
                        # Critical trigger가 승인됐는데 알람 이력이 생성되지
                        # 않았다면 Telegram 결과를 해당 이력에
                        # 연결할 수 없으므로 정상 저장으로 오인하지 않게 한다.
                        self._metrics.api_other_errors += 1
                        _log.error(
                            "backend POST inconsistent: do_alarm=True but "
                            "alert_id=None (capture_id=%s)",
                            data.get("capture_id"),
                        )
                        self._op_log(
                            "실패",
                            "Critical 알람의 alert_id가 생성되지 않았습니다",
                        )
                    elif alert_id is not None:
                        self._metrics.api_successes += 1
                        _log.info(
                            "backend alarm POST ok: capture_id=%s alert_id=%s",
                            data.get("capture_id"),
                            alert_id,
                        )
                        self._trace(
                            "saved alert_id=%s to result dict",
                            alert_id,
                        )
                    else:
                        self._metrics.api_successes += 1
                        _log.info(
                            "backend measurement POST ok: capture_id=%s "
                            "(do_alarm=False, alert_id not expected)",
                            data.get("capture_id"),
                        )
                else:
                    _log.warning("backend POST rejected: %s", data)
                    self._metrics.api_other_errors += 1
            else:
                self._record_api_result(False, status_code=resp.status_code, error_kind="http")
        except requests.exceptions.Timeout:
            self._metrics.api_timeouts += 1
        except requests.exceptions.ConnectionError:
            self._metrics.api_connection_errors += 1
        except Exception as exc:
            self._metrics.api_other_errors += 1
            _log.error("measurement POST failed: %s", exc, exc_info=True)
            self._op_log("실패", str(exc))
        finally:
            if backend_event is not None:
                try:
                    self._trace("backend_event.set() — alert_id=%s", result.get("alert_id"))
                    backend_event.set()
                except Exception:
                    pass
            local_event_id = result.get("_local_event_id")
            if local_event_id:
                self._on_link(local_event_id, result.get("alert_id"))
