"""대시보드 운영 지표 집계와 표시 문구."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class RuntimeMetrics:
    connection_attempts: int = 0
    connection_successes: int = 0
    capture_attempts: int = 0
    capture_successes: int = 0
    analysis_ok: int = 0          # 분석 정상 완료 (저장된 파일 기반)
    analysis_fail: int = 0        # 분석 실패
    image_quality_checks: int = 0
    image_quality_successes: int = 0
    exception_count: int = 0
    anomaly_today: int = 0
    api_successes: int = 0
    api_timeouts: int = 0
    api_http_4xx: int = 0
    api_http_5xx: int = 0
    api_connection_errors: int = 0
    api_other_errors: int = 0

    @staticmethod
    def rate(ok: int, total: int) -> float:
        return 100.0 if total == 0 else ok * 100.0 / total

    @property
    def api_failures(self) -> int:
        return (
            self.api_timeouts + self.api_http_4xx + self.api_http_5xx
            + self.api_connection_errors + self.api_other_errors
        )

    def record_api_result(
        self,
        success: bool,
        status_code: Optional[int] = None,
        error_kind: Optional[str] = None,
    ) -> None:
        """카메라·백엔드 요청 한 건의 성공 또는 실패 유형을 집계한다."""
        if success:
            self.api_successes += 1
        elif error_kind == "timeout":
            self.api_timeouts += 1
        elif error_kind == "connection":
            self.api_connection_errors += 1
        elif status_code is not None and 400 <= int(status_code) < 500:
            self.api_http_4xx += 1
        elif status_code is not None and 500 <= int(status_code) < 600:
            self.api_http_5xx += 1
        else:
            self.api_other_errors += 1

    def api_success_rate(self) -> Optional[float]:
        """집계된 요청이 없으면 None, 있으면 성공률(%)을 돌려준다."""
        total = self.api_successes + self.api_failures
        if total == 0:
            return None
        return 100.0 * self.api_successes / total


def classify_api_error_message(message: str) -> tuple[Optional[int], str]:
    """캡처 로그 문구에서 HTTP 상태 코드와 실패 유형을 추출한다."""
    lower = message.lower()
    match = re.search(r"http\s+(\d{3})", lower)
    status_code = int(match.group(1)) if match else None

    if "timeout" in lower:
        error_kind = "timeout"
    elif "connection" in lower:
        error_kind = "connection"
    elif status_code is not None:
        error_kind = "http"
    else:
        error_kind = "other"
    return status_code, error_kind


def connection_stability_text(metrics: RuntimeMetrics, rate: float) -> str:
    return (
        f"API 연결 안정성 {rate:.1f}% · Timeout {metrics.api_timeouts} · "
        f"4xx {metrics.api_http_4xx} · 5xx {metrics.api_http_5xx}"
    )


def operating_log_summary_text(metrics: RuntimeMetrics, lifecycle: str) -> str:
    connection_rate = metrics.rate(
        metrics.connection_successes,
        metrics.connection_attempts,
    )
    capture_rate = metrics.rate(
        metrics.capture_successes,
        metrics.capture_attempts,
    )
    return (
        f"연결 성공률 {connection_rate:.1f}%   |   "
        f"캡처 성공률 {capture_rate:.1f}%   |   "
        f"분석 정상 완료 {metrics.analysis_ok}회   |   "
        f"예외 처리 {metrics.exception_count}회   |   "
        f"상태 {lifecycle}"
    )
