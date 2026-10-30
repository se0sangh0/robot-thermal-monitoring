"""대시보드의 카메라 연결 확인과 Backend API 요청.

모든 요청 함수는 Worker 스레드에서 호출된다. Tk 위젯이나 대시보드 상태를
직접 바꾸지 않고 결과만 반환하며, 화면 반영은 호출한 쪽이 Tk 스레드에서
처리한다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import requests

from ..capture.capture import camera_image_url
from ..config import bounded_backend_timeout
from ..logger import get_logger

# 기존 대시보드 로그와 같은 이름을 써서 로그 파일 형식을 유지한다.
_file_log = get_logger("tools.dashboard")

CAMERA_PROBE_TIMEOUT_SEC = 5
ALERT_FETCH_LIMIT = 5000


def _timeout(backend_cfg) -> float:
    return bounded_backend_timeout(backend_cfg.timeout_sec)


def probe_camera(camera_ip: str) -> dict:
    """카메라 이미지 URL에 한 번 요청해 ok/status_code/error_kind를 반환한다."""
    result = {"ok": False, "status_code": None, "error_kind": None}
    try:
        response = requests.get(
            camera_image_url(camera_ip),
            timeout=CAMERA_PROBE_TIMEOUT_SEC,
        )
        result["status_code"] = response.status_code
        result["ok"] = response.status_code == 200
        if not result["ok"]:
            result["error_kind"] = "http"
    except requests.exceptions.Timeout:
        result["error_kind"] = "timeout"
    except requests.exceptions.ConnectionError:
        result["error_kind"] = "connection"
    except Exception:
        result["error_kind"] = "other"
    return result


def post_operation_log(backend_cfg, category: str, result: str, detail: str) -> None:
    """운영 로그 한 건을 Backend에 저장한다. 실패해도 대시보드는 계속 동작한다."""
    payload = {
        "category": category,
        "action": category,
        "result": result,
        "detail": {"message": detail},
    }
    try:
        requests.post(
            f"{backend_cfg.url}/api/operation-logs",
            json=payload,
            timeout=_timeout(backend_cfg),
        )
    except requests.RequestException:
        _file_log.debug("operation_logs API unavailable", exc_info=True)


def fetch_temperature_trend(backend_cfg, hours: int, limit: int) -> Optional[list]:
    """선택 기간의 온도 추이 점 목록을 반환한다. 응답이 올바르지 않으면 None."""
    resp = requests.get(
        f"{backend_cfg.url}/api/temperature-trend",
        params={
            "hours": hours,
            "limit": limit,
        },
        timeout=_timeout(backend_cfg),
    )
    if resp.status_code != 200:
        return None
    points = resp.json().get("points", [])
    if not isinstance(points, list):
        return None
    return points


def fetch_alerts(backend_cfg, hours: int, limit: int = ALERT_FETCH_LIMIT) -> Optional[list]:
    """GET /api/alerts 결과 목록을 반환한다. 응답이 올바르지 않으면 None."""
    resp = requests.get(
        f"{backend_cfg.url}/api/alerts",
        params={
            "limit": limit,
            "hours": hours,
        },
        timeout=_timeout(backend_cfg),
    )
    if resp.status_code != 200:
        return None
    data = resp.json()
    alerts = data.get("alerts", [])
    if not isinstance(alerts, list):
        return None
    return alerts


def acknowledge_alert(backend_cfg, backend_id) -> tuple[bool, Optional[str], str]:
    """PATCH /api/alerts/{id}로 확인 처리하고 (성공 여부, 확인 시각, 실패 사유)를 반환한다."""
    success = False
    detail = ""
    acknowledged_at = None
    try:
        resp = requests.patch(
            f"{backend_cfg.url}/api/alerts/{backend_id}",
            json={"event_status": "acknowledged"},
            timeout=_timeout(backend_cfg),
        )
        if resp.status_code == 200:
            data = resp.json()
            success = (
                data.get("status") == "updated"
                and data.get("event_status") == "acknowledged"
            )
            if success:
                acknowledged_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            else:
                detail = str(data.get("error") or data)
        else:
            detail = f"HTTP {resp.status_code}"
    except Exception as exc:
        detail = str(exc)
    return success, acknowledged_at, detail


def _parse_measured_at(value) -> datetime:
    """Backend 시각 문자열을 로컬 naive datetime으로 바꾼다."""
    measured_at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if measured_at.tzinfo is not None:
        measured_at = measured_at.astimezone().replace(tzinfo=None)
    return measured_at


def merge_temperature_points(
    history: list[tuple[datetime, float]],
    points: list[dict],
    cutoff: datetime,
) -> list[tuple[datetime, float]]:
    """메모리의 실시간 측정값과 Backend 추이 점을 시각 기준으로 합친다."""
    merged = {
        captured_at: float(temperature)
        for captured_at, temperature in history
        if captured_at >= cutoff
    }
    for point in points:
        try:
            measured_at = _parse_measured_at(point.get("measured_at", ""))
            if measured_at < cutoff:
                continue
            temperature = float(point["max_temp"])
        except (KeyError, TypeError, ValueError):
            continue
        merged[measured_at] = temperature
    return sorted(merged.items())
