"""Backend history, acknowledgment and operation-log requests.

These functions have no Tk dependency. Callers own scheduling and presentation.
"""
from datetime import datetime

import requests

from ..config import bounded_backend_timeout
from ..logger import get_logger

_log = get_logger("tools.dashboard")


def fetch_temperature_history(cfg, *, hours, limit):
    if not cfg.backend.enabled:
        return None
    try:
        response = requests.get(
            f"{cfg.backend.url.rstrip('/')}/api/temperature-trend",
            params={"hours": hours, "limit": limit},
            timeout=bounded_backend_timeout(cfg.backend.timeout_sec),
        )
        if response.status_code != 200:
            _log.warning("backend temperature trend sync failed: HTTP %s", response.status_code)
            return None
        data = response.json()
        points = data.get("points") if isinstance(data, dict) else None
        if not isinstance(points, list):
            _log.warning("backend temperature trend sync failed: invalid response")
            return None
        return points
    except Exception as exc:
        _log.warning("backend temperature trend sync failed: %s", exc)
        return None


def fetch_alert_history(cfg, *, hours, limit=5000):
    if not cfg.backend.enabled:
        return None
    try:
        response = requests.get(
            f"{cfg.backend.url.rstrip('/')}/api/alerts",
            params={"limit": limit, "hours": hours},
            timeout=bounded_backend_timeout(cfg.backend.timeout_sec),
        )
        if response.status_code != 200:
            _log.warning("backend alert sync failed: HTTP %s", response.status_code)
            return None
        data = response.json()
        alerts = data.get("alerts") if isinstance(data, dict) else None
        if not isinstance(alerts, list):
            _log.warning("backend alert sync failed: invalid response")
            return None
        return alerts
    except Exception as exc:
        _log.warning("backend alert sync failed: %s", exc)
        return None


def acknowledge_backend_alert(cfg, backend_id):
    """Return success, acknowledgment timestamp, and error detail."""
    try:
        response = requests.patch(
            f"{cfg.backend.url.rstrip('/')}/api/alerts/{backend_id}",
            json={"event_status": "acknowledged"},
            timeout=bounded_backend_timeout(cfg.backend.timeout_sec),
        )
        if response.status_code != 200:
            return False, None, f"HTTP {response.status_code}"
        data = response.json()
        success = data.get("status") == "updated" and data.get("event_status") == "acknowledged"
        if success:
            return True, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ""
        return False, None, str(data.get("error") or data)
    except Exception as exc:
        return False, None, str(exc)


def persist_operation_log(cfg, category, result, detail):
    payload = {
        "category": category,
        "action": category,
        "result": result,
        "detail": {"message": detail},
    }
    try:
        response = requests.post(
            f"{cfg.backend.url.rstrip('/')}/api/operation-logs",
            json=payload,
            timeout=bounded_backend_timeout(cfg.backend.timeout_sec),
        )
        if not 200 <= response.status_code < 300:
            _log.warning("operation log save failed: HTTP %s", response.status_code)
            return
        body = response.json()
        if not isinstance(body, dict) or body.get("status") != "created":
            _log.warning("operation log save failed: invalid response")
    except (requests.RequestException, ValueError) as exc:
        _log.warning("operation log save failed: %s", type(exc).__name__)
