"""Decide whether a captured frame can affect monitoring and alarm state."""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Optional


@dataclass(frozen=True)
class CaptureHistory:
    last_alarm_capture_id: Optional[str] = None
    last_quality_capture_id: Optional[str] = None
    latest_pair_quality_ok: bool = False
    last_successful_capture_at: Optional[datetime] = None


@dataclass(frozen=True)
class CaptureDecision:
    captured_at: datetime
    capture_id: str
    capture_age: float
    quality_ok: bool
    fresh: bool
    is_new_capture: bool
    new_alarm_capture: bool
    eligible: bool
    history: CaptureHistory


def accept_capture(
    result: dict,
    history: CaptureHistory,
    *,
    monitoring: bool,
    capture_started_at: Optional[datetime],
    refresh_seconds: float,
    capture_interval_sec: float,
    commit_alarm: Callable[[dict], None],
    now: Optional[datetime] = None,
) -> CaptureDecision:
    """Commit a new usable frame's alarm before returning updated capture history.

    The caller owns the returned history. A failed alarm commit raises and leaves
    the supplied immutable history unchanged, allowing a later retry.
    """
    now = now or datetime.now()
    captured_at = result.get("captured_at") or now
    quality_ok = bool(result.get("image_quality_ok", False))
    capture_id = str(result.get("base", ""))
    freshness_limit = max(refresh_seconds * 2, float(capture_interval_sec) * 2) + 5.0
    capture_age = max(0.0, (now - captured_at).total_seconds())
    fresh = capture_age <= freshness_limit
    is_new_capture = bool(capture_id) and capture_id != history.last_quality_capture_id
    new_alarm_capture = bool(capture_id) and capture_id != history.last_alarm_capture_id
    current_session = capture_started_at is None or captured_at >= capture_started_at
    eligible = bool(monitoring and current_session and fresh and quality_ok)

    updated_history = history
    if eligible and new_alarm_capture:
        commit_alarm(result)
        updated_history = replace(updated_history, last_alarm_capture_id=capture_id)
    else:
        result["alarm"] = False
    if is_new_capture:
        updated_history = replace(
            updated_history,
            last_quality_capture_id=capture_id,
            latest_pair_quality_ok=quality_ok,
        )
    if eligible and new_alarm_capture:
        updated_history = replace(
            updated_history,
            last_successful_capture_at=captured_at,
            latest_pair_quality_ok=True,
        )
    return CaptureDecision(
        captured_at=captured_at,
        capture_id=capture_id,
        capture_age=capture_age,
        quality_ok=quality_ok,
        fresh=fresh,
        is_new_capture=is_new_capture,
        new_alarm_capture=new_alarm_capture,
        eligible=eligible,
        history=updated_history,
    )
