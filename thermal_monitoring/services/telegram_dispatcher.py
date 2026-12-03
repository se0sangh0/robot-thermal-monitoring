"""Telegram 알람 전송 결정·실행·DB 기록 — ProductDashboard delegate."""

from __future__ import annotations

import os
import threading
import tempfile
import time
from datetime import datetime
from typing import Optional

import cv2

from ..analysis.threshold import Status
from ..logger import get_logger

_log = get_logger("tools.telegram_dispatcher")


class TelegramDispatcher:
    """ProductDashboard의 텔레그램 알람 전송 및 백엔드 DB 기록을 위임받는다."""

    RETRY_BACKOFF_SECONDS = 60.0
    BACKEND_LINK_AUDIT_WAIT_SECONDS = 15.0
    MAX_PENDING_ALERTS = 16
    MAX_OVERLAY_BYTES = 2 * 1024 * 1024

    def __init__(self, *, get_backend_url, on_log):
        self._get_backend_url = get_backend_url
        self._on_log = on_log
        self._last_telegram_capture: Optional[tuple[datetime, str]] = None
        self._pending_result: Optional[dict] = None
        self._queued_results: list[tuple[dict, object, bool]] = []
        self._pending_captured_at = None
        self._pending_quality_ok = False
        self._pending_attempt_count = 0
        self._last_attempt_monotonic = 0.0
        self._dispatch_inflight = False
        self._cancel_on_failure = None
        self._state_lock = threading.Lock()
        self._dispatch_gate = threading.RLock()
        self._closed = False

    # ── helpers ──────────────────────────────────────────────

    def _op_log(self, result: str, detail: str):
        self._on_log(result, detail)

    def close(self) -> None:
        """Stop scheduling new sends; a network request already started may finish."""
        with self._dispatch_gate:
            with self._state_lock:
                self._closed = True
                self._pending_result = None
                self._queued_results.clear()
                self._pending_captured_at = None
                self._pending_quality_ok = False
                self._pending_attempt_count = 0
                self._last_attempt_monotonic = 0.0
                self._cancel_on_failure = None

    def _is_closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def _trace(self, msg: str, *args):
        _log.debug(f"[TELEGRAM] {msg}", *args)

    # ── 전송 결정 ────────────────────────────────────────────

    def _compact_alarm_result(self, result: dict) -> dict:
        overlay = result.get("overlay")
        overlay_bytes = getattr(overlay, "nbytes", None)
        if overlay is not None:
            if (
                not isinstance(overlay_bytes, int)
                or overlay_bytes <= 0
                or overlay_bytes > self.MAX_OVERLAY_BYTES
            ):
                overlay = None
            else:
                try:
                    overlay = overlay.copy()
                except Exception:
                    overlay = None
            if overlay is None:
                _log.warning("Telegram alarm image omitted: image cannot be safely retained")
                self._op_log(
                    "경고",
                    "알람 이미지를 보관할 수 없어 텍스트로 전송합니다",
                )
        link = result.get("_backend_link")
        if not isinstance(link, dict):
            link = {"alert_id": result.get("alert_id")}
            result["_backend_link"] = link
        destination = result.get("_backend_destination")
        return {
            "base": str(result.get("base", ""))[:512],
            "roi_name": str(result.get("roi_name") or "")[:512],
            "max_temp": result["max_temp"],
            "measurement_status": result.get(
                "measurement_status", result.get("alarm_status", result.get("status"))
            ),
            "overlay": overlay,
            "_backend_posted_event": result.get("_backend_posted_event"),
            "_backend_link": link,
            "_backend_destination": dict(destination) if isinstance(destination, dict) else None,
        }

    def maybe_dispatch(
        self,
        result: dict,
        quality_ok: bool,
        captured_at,
    ) -> None:
        """상태 머신이 승인한 Critical 알람만 전송한다."""
        triggered = bool(result.get("alarm"))
        current_status = result.get("alarm_status", result.get("status"))
        queue_full = False

        with self._state_lock:
            if self._closed:
                return
            roi_statuses = result.get("_roi_alarm_statuses")
            if isinstance(roi_statuses, dict) and self._pending_result is not None:
                pending_status = roi_statuses.get(self._pending_result.get("roi_name") or "")
            else:
                # Compatibility with callers that only provide a single status.
                pending_status = current_status
            if pending_status == Status.NORMAL and self._pending_result is not None:
                if self._dispatch_inflight:
                    # Let an ongoing delivery finish, but do not retry it after
                    # recovery. Other already-detected ROI events remain queued.
                    self._cancel_on_failure = self._pending_result
                elif self._pending_attempt_count > 0 or not self._pending_quality_ok:
                    self._pending_result = None
                    self._pending_captured_at = None
                    self._pending_quality_ok = False
                    self._pending_attempt_count = 0
                    self._last_attempt_monotonic = 0.0
                    if self._queued_results:
                        queued_result, queued_capture, queued_quality = self._queued_results.pop(0)
                        self._pending_result = queued_result
                        self._pending_captured_at = queued_capture
                        self._pending_quality_ok = queued_quality

            event_key = (captured_at, result.get("roi_name") or "")
            pending_key = (self._pending_captured_at, (self._pending_result or {}).get("roi_name") or "")
            queued_keys = {(item[1], item[0].get("roi_name") or "") for item in self._queued_results}
            if (
                triggered
                and event_key != self._last_telegram_capture
                and (event_key != pending_key or self._pending_result is self._cancel_on_failure)
                and event_key not in queued_keys
            ):
                if self._pending_result is None:
                    self._pending_result = self._compact_alarm_result(result)
                    self._pending_captured_at = captured_at
                    self._pending_quality_ok = quality_ok
                    self._pending_attempt_count = 0
                    self._last_attempt_monotonic = 0.0
                elif len(self._queued_results) < self.MAX_PENDING_ALERTS - 1:
                    compact_result = self._compact_alarm_result(result)
                    self._queued_results.append((compact_result, captured_at, quality_ok))
                else:
                    queue_full = True
            elif (
                self._pending_result is not None
                and self._pending_attempt_count == 0
                and not self._pending_quality_ok
                and quality_ok
                and current_status == Status.CRITICAL
            ):
                # A trigger detected from a bad frame must never send that frame
                # later. Replace it with the first valid frame while the same
                # abnormal condition is still active.
                self._pending_result = self._compact_alarm_result(result)
                self._pending_captured_at = captured_at
                self._pending_quality_ok = True

            pending_result = self._pending_result
            pending_captured_at = self._pending_captured_at
            pending_quality_ok = self._pending_quality_ok

        if queue_full:
            roi_name = str(result.get("roi_name") or "ROI")[:512]
            _log.error("Telegram alarm queue full: new alarm not queued for ROI %s", roi_name)
            self._op_log("실패", f"Telegram 대기열이 가득 차 {roi_name} 알람을 전송 목록에 넣지 못했습니다")

        if pending_result is None:
            self._trace(
                "SKIP — no critical alarm trigger (alarm=%s status=%s)",
                result.get("alarm", False), current_status,
            )
            return

        from ..analysis import notifier
        settings = notifier.get_settings()

        if not settings["configured"]:
            self._trace("SKIP — not configured")
            self._op_log("실패", "미로그인 — 환경설정에서 Telegram에 로그인하세요")
            return
        if not settings["enabled"]:
            self._trace("SKIP — disabled")
            self._op_log("실패", "알림 전송 비활성화")
            return
        if not pending_quality_ok:
            self._trace(
                "SKIP — quality not ok: %s",
                pending_result.get("image_quality_reason", "?"),
            )
            self._op_log(
                "실패",
                pending_result.get("image_quality_reason", "영상 품질 미달로 미발송"),
            )
            return

        now = time.monotonic()
        with self._state_lock:
            if self._closed:
                return
            if self._dispatch_inflight:
                self._trace("SKIP — dispatch already in flight")
                return
            if self._pending_result is None:
                return
            if (
                self._pending_attempt_count > 0
                and now - self._last_attempt_monotonic < self.RETRY_BACKOFF_SECONDS
            ):
                self._trace(
                    "SKIP — retry backoff %.1fs remaining",
                    self.RETRY_BACKOFF_SECONDS - (now - self._last_attempt_monotonic),
                )
                return
            pending_result = self._pending_result
            pending_captured_at = self._pending_captured_at
            is_retry = self._pending_attempt_count > 0
            self._pending_attempt_count += 1
            self._last_attempt_monotonic = now
            self._dispatch_inflight = True

        self._trace(
            "DISPATCH — base=%s temp=%.1f retry=%s",
            pending_result.get("base", "?"),
            pending_result["max_temp"],
            is_retry,
        )
        self._op_log(
            "처리 중",
            f"{pending_result.get('roi_name', 'ROI')} · "
            f"{pending_result['max_temp']:.1f}°C",
        )
        try:
            # Serialize the actual thread start with close(), not only queue selection.
            with self._dispatch_gate:
                with self._state_lock:
                    if self._closed:
                        self._dispatch_inflight = False
                        return
                self._dispatch(pending_result, pending_captured_at)
        except Exception as exc:
            # Thread creation and test doubles can fail synchronously. Release
            # the in-flight guard so the pending alarm remains retryable.
            self._complete_dispatch(False, pending_captured_at, pending_result.get("roi_name"), pending_result)
            _log.error("Telegram dispatch start error: %s", exc, exc_info=True)
            self._op_log("실패", f"전송 시작 실패: {exc}")

    # ── 전송 실행 ────────────────────────────────────────────

    def _complete_dispatch(self, success: bool, captured_at, roi_name=None, attempt_result=None) -> None:
        """Complete an attempt without losing a replacement pending alarm."""
        next_result = None
        with self._state_lock:
            self._dispatch_inflight = False
            pending = self._pending_result
            matches_pending = (
                pending is not None
                and (pending is attempt_result if attempt_result is not None else (
                    self._pending_captured_at == captured_at
                    and (roi_name is None or pending.get("roi_name") == roi_name)
                ))
            )
            if success:
                self._last_telegram_capture = (captured_at, roi_name or "")
            cancel_failed_attempt = matches_pending and pending is self._cancel_on_failure
            if matches_pending and (success or cancel_failed_attempt):
                self._cancel_on_failure = None
                self._pending_result = None
                self._pending_captured_at = None
                self._pending_quality_ok = False
                self._pending_attempt_count = 0
                self._last_attempt_monotonic = 0.0
                if self._queued_results:
                    queued_result, queued_capture, queued_quality = self._queued_results.pop(0)
                    self._pending_result = queued_result
                    self._pending_captured_at = queued_capture
                    self._pending_quality_ok = queued_quality
            # A Normal frame may have canceled this attempt and a new alarm
            # may already be waiting behind it. Do not strand the new alarm
            # when the old attempt succeeds or fails.
            if self._pending_result is not None and (not matches_pending or success or cancel_failed_attempt):
                next_result = (
                    self._pending_result, self._pending_quality_ok, self._pending_captured_at
                )
        if next_result is not None:
            self.maybe_dispatch(*next_result)

    def _record_unlinked_delivery_after_backend_post(
        self,
        result: dict,
        backend_event,
        *,
        success: bool,
        backend_url: str | None,
    ) -> None:
        """Link an already-sent Telegram result once a slow POST yields an ID.

        Alarm transmission never waits for database persistence.  This bounded
        background waiter restores the audit trail when the concurrent
        measurement POST completes shortly afterwards, without adding latency
        to the Critical notification path.
        """

        if backend_event is None:
            return

        def record() -> None:
            try:
                if not backend_event.wait(self.BACKEND_LINK_AUDIT_WAIT_SECONDS):
                    _log.warning(
                        "Telegram delivery audit not linked within %.1fs",
                        self.BACKEND_LINK_AUDIT_WAIT_SECONDS,
                    )
                    return
                link = result.get("_backend_link")
                alert_id = link.get("alert_id") if isinstance(link, dict) else result.get("alert_id")
                if alert_id is None:
                    _log.warning(
                        "Telegram delivery audit unavailable: backend returned no alert_id"
                    )
                    return
                from ..analysis.notifier import save_delivery_result

                saved = save_delivery_result(
                    alert_id=int(alert_id),
                    success=success,
                    http_status=None,
                    error_message=(
                        None
                        if success
                        else "Telegram dispatch failed before backend alert link"
                    ),
                    retry_count=0,
                    backend_url=backend_url,
                )
                if not saved:
                    _log.warning("Telegram delivery audit POST failed for linked alert")
            except Exception as exc:
                # Do not permit best-effort auditing to affect alarm retry or
                # reveal backend/credential values in a UI callback.
                _log.warning(
                    "Telegram delivery audit link failed (%s)",
                    type(exc).__name__,
                )

        threading.Thread(target=record, daemon=True).start()

    def _dispatch(self, result: dict, captured_at):
        temp = float(result.get("max_temp", 0.0))
        overlay = result.get("overlay")
        base = str(result.get("base", "")) or "latest"
        destination = result.get("_backend_destination")
        backend_url = (
            destination["url"] if isinstance(destination, dict)
            else self._get_backend_url()
        )
        status = result.get(
            "measurement_status",
            result.get("alarm_status", result.get("status", Status.CRITICAL)),
        )
        status_value = status.value if isinstance(status, Status) else str(status)

        def work():
            if self._is_closed():
                self._complete_dispatch(False, captured_at, result.get("roi_name"), result)
                return
            from ..analysis.notifier import send_alarm

            self._trace("worker START: base=%s temp=%.1f status=%s", base, temp, status_value)

            # Critical notification is independent of database persistence.
            # Waiting for a slow/unavailable DB here can delay a factory alarm
            # by twelve seconds, so capture the ID only if it is already ready.
            backend_event = result.get("_backend_posted_event")
            link = result.get("_backend_link")
            alert_id = link.get("alert_id") if isinstance(link, dict) else result.get("alert_id")
            if alert_id is None and backend_event is not None and backend_event.is_set():
                alert_id = link.get("alert_id") if isinstance(link, dict) else result.get("alert_id")
            if alert_id is None and backend_event is not None:
                _log.warning("backend alert link is not ready; sending Telegram without DB link")

            tmp_path = None
            image_path = ""
            ok = False
            delivery_attempted = False

            def mark_delivery_attempted():
                nonlocal delivery_attempted
                delivery_attempted = True

            if overlay is not None:
                try:
                    encoded_ok, encoded = cv2.imencode(".jpg", overlay)
                    if encoded_ok:
                        with tempfile.NamedTemporaryFile(
                            prefix="robot_thermal_monitoring_alarm_", suffix=".jpg", delete=False,
                        ) as temporary:
                            tmp_path = temporary.name
                            temporary.write(encoded.tobytes())
                        image_path = tmp_path
                except Exception:
                    image_path = ""

            try:
                if self._is_closed():
                    return
                self._trace(
                    "calling send_alarm alert_id=%s image=%s", alert_id, bool(image_path),
                )
                ok = send_alarm(
                    image_path=image_path,
                    temp=temp,
                    status=status_value,
                    alert_id=alert_id,
                    backend_url=backend_url,
                    roi_name=result.get("roi_name") or None,
                    is_cancelled=self._is_closed,
                    on_attempt=mark_delivery_attempted,
                )
                self._trace("send_alarm returned ok=%s", ok)
                self._op_log(
                    "성공" if ok else "실패",
                    f"{temp:.1f}°C · {'사진' if image_path else '텍스트'}",
                )
            except RuntimeError:
                self._op_log("실패", "dashboard 환경 파일의 BOT_TOKEN / CHAT_ID를 확인하세요")
            except Exception as e:
                # Requests exceptions can contain the token-bearing Telegram
                # endpoint.  Keep both logs and UI status free of that value.
                _log.error("Telegram dispatch error (%s)", type(e).__name__)
                self._op_log("실패", f"전송 오류 ({type(e).__name__})")
            finally:
                if delivery_attempted and alert_id is None:
                    self._record_unlinked_delivery_after_backend_post(
                        result,
                        backend_event,
                        success=ok,
                        backend_url=backend_url,
                    )
                if tmp_path:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                self._complete_dispatch(ok, captured_at, result.get("roi_name"), result)

        threading.Thread(target=work, daemon=True).start()
