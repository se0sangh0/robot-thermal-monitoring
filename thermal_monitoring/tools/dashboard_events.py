"""대시보드 알림 이벤트 목록 처리.

이벤트는 dict 하나로 표현한다. 이 모듈의 함수는 이벤트 목록만 읽거나
바꾸며 Tk 위젯은 다루지 않는다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

PENDING_ACTION = "확인 필요"
ACKNOWLEDGED_ACTION = "확인 완료"
MAX_EVENTS = 5000


def make_local_event(
    state,
    temp,
    action,
    roi_name="ROI-01",
    event_time=None,
) -> dict:
    """대시보드에서 감지한 알림을 이벤트 dict로 만든다."""
    now = event_time or datetime.now()
    if temp is not None:
        temperature = float(temp)
    else:
        temperature = 0.0
    return {
        "id": now.strftime("%Y%m%d%H%M%S_%f"),
        "time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "asset": roi_name,
        "state": state,
        "temp": temperature,
        "action": action,
        "acknowledged_at": None,
    }


def find_event(events: list[dict], event_id) -> Optional[dict]:
    for event in events:
        if event.get("id") == event_id:
            return event
    return None


def find_backend_event(events: list[dict], backend_id: str) -> Optional[dict]:
    for event in events:
        if event.get("backend_id") == backend_id:
            return event
    return None


def is_event_busy(event: dict) -> bool:
    """확인 처리나 Backend 연결이 아직 끝나지 않은 이벤트인지 확인한다."""
    return bool(event.get("ack_pending") or event.get("backend_pending"))


def mark_event_acknowledged(event: dict, acknowledged_at=None) -> None:
    event["action"] = ACKNOWLEDGED_ACTION
    event["ack_pending"] = False
    if not acknowledged_at:
        acknowledged_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    event["acknowledged_at"] = acknowledged_at


def events_within_hours(events: list[dict], hours: int) -> list[dict]:
    """발생 시각이 최근 ``hours`` 안인 이벤트만 반환한다."""
    cutoff = datetime.now() - timedelta(hours=hours)
    recent = []
    for event in events:
        try:
            occurred_at = datetime.fromisoformat(str(event.get("time", "")))
        except ValueError:
            occurred_at = datetime.now()
        if occurred_at >= cutoff:
            recent.append(event)
    return recent


def pending_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event["action"] == PENDING_ACTION]


def filter_events_by_action(events: list[dict], selected_filter: str) -> list[dict]:
    """알림 이력 창의 상태 필터(미확인/확인 완료/전체)를 적용한다."""
    if selected_filter == "미확인":
        return pending_events(events)
    if selected_filter == "확인 완료":
        return [event for event in events if event["action"] == ACKNOWLEDGED_ACTION]
    return events


def alert_table_row(event: dict) -> tuple[tuple, str]:
    """알림 이력 표의 한 행 값과 색상 태그를 반환한다."""
    state = event.get("state", "")
    if state in ("Critical", "위험"):
        severity = "위험"
        tag = "critical"
    else:
        severity = "경고"
        tag = "warning"

    if is_event_busy(event):
        action = "처리 중"
    else:
        action = event.get("action", "")

    values = (
        event.get("time", ""),
        event.get("asset", "ROI"),
        f"{float(event.get('temp', 0)):.1f}°C",
        severity,
        action,
    )
    return values, tag


def period_label_for_hours(
    periods: dict[str, int],
    hours: int,
    default: str = "7일",
) -> str:
    for label, period_hours in periods.items():
        if period_hours == hours:
            return label
    return default


def link_backend_alert(events: list[dict], local_event_id, alert_id) -> bool:
    """로컬 이벤트에 Backend alert ID를 연결하고 같은 ID의 중복을 합친다.

    로컬 이벤트를 찾지 못하면 아무것도 바꾸지 않고 False를 반환한다.
    """
    if not local_event_id:
        return False
    event = find_event(events, local_event_id)
    if event is None:
        return False

    event["backend_pending"] = False
    if alert_id is None:
        return True

    backend_id = str(alert_id)
    event["backend_id"] = backend_id
    duplicates = [
        candidate
        for candidate in events
        if candidate is not event and candidate.get("backend_id") == backend_id
    ]
    for duplicate in duplicates:
        if duplicate.get("action") == ACKNOWLEDGED_ACTION:
            mark_event_acknowledged(event, duplicate.get("acknowledged_at"))
        elif duplicate.get("ack_pending"):
            event["ack_pending"] = True
        events.remove(duplicate)
    return True


def _backend_alert_fields(
    alert: dict,
    alert_id: str,
    existing_event: Optional[dict],
) -> dict:
    event_status = alert.get("event_status", "open")
    if event_status in ("acknowledged", "resolved"):
        action = ACKNOWLEDGED_ACTION
    else:
        action = PENDING_ACTION
    # 확인 요청을 보낸 직후 Backend가 아직 open이면 처리 중 표시를 유지한다.
    ack_pending = bool(
        existing_event is not None
        and existing_event.get("ack_pending")
        and event_status == "open"
    )
    return {
        "backend_id": alert_id,
        "time": alert.get("occurred_at", "")[:19].replace("T", " "),
        "asset": alert.get("roi_name", "ROI"),
        "state": alert.get("severity", "normal").capitalize(),
        "temp": float(alert.get("max_temp", 0)),
        "action": action,
        "ack_pending": ack_pending,
        "acknowledged_at": alert.get("acknowledged_at"),
    }


def merge_backend_alerts(events: list[dict], alerts: list[dict]) -> None:
    """Backend 알림 목록을 ``events``에 제자리 병합하고 최신순으로 정렬한다."""
    for alert in alerts:
        alert_id = str(alert.get("alert_id", ""))
        if not alert_id:
            continue
        event = find_backend_event(events, alert_id)
        fields = _backend_alert_fields(alert, alert_id, event)
        if event is None:
            events.insert(0, {"id": f"be_{alert_id}", **fields})
        else:
            event.update(fields)
    events.sort(key=lambda event: event.get("time", ""), reverse=True)
    del events[MAX_EVENTS:]
