#!/usr/bin/env python3
"""Product dashboard entry point with desktop-safe crash reporting."""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import sys
import traceback

from thermal_monitoring.runtime_lock import DashboardAlreadyRunningError


def _application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _prepare_desktop_environment() -> Path:
    root = _application_root()
    os.chdir(root)
    runtime_paths = (
        ("ROBOT_THERMAL_MONITORING_CONFIG", "THERMOGUARD_CONFIG", root / "config.json"),
        ("ROBOT_THERMAL_MONITORING_DASHBOARD_ENV", "THERMOGUARD_DASHBOARD_ENV", root / ".env"),
        ("ROBOT_THERMAL_MONITORING_LOG_DIR", "THERMOGUARD_LOG_DIR", root / "logs"),
    )
    for canonical, legacy, path in runtime_paths:
        if canonical not in os.environ and legacy not in os.environ:
            os.environ[canonical] = str(path)
    return root


def _report_startup_error(root: Path, error: BaseException) -> None:
    details = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    configured_log_dir = (
        os.environ.get("ROBOT_THERMAL_MONITORING_LOG_DIR", "").strip()
        or os.environ.get("THERMOGUARD_LOG_DIR", "").strip()
    )
    log_dir = (
        Path(os.path.expandvars(os.path.expanduser(configured_log_dir)))
        if configured_log_dir
        else root / "logs"
    )
    log_path = log_dir / "startup-error.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(details, encoding="utf-8")
    except OSError:
        log_path = root / "startup-error.log"
        try:
            log_path.write_text(details, encoding="utf-8")
        except OSError:
            pass

    message = (
        "로봇 열화상 모니터링을 시작하지 못했습니다.\n\n"
        f"{type(error).__name__}: {error}\n\n"
        f"상세 오류: {log_path}"
    )
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None, message, "로봇 열화상 모니터링 실행 오류", 0x10
        )
    except Exception:
        print(message, file=sys.stderr)


def run() -> int:
    root = _prepare_desktop_environment()
    try:
        from thermal_monitoring.ui.product_dashboard import main

        return int(main() or 0)
    except DashboardAlreadyRunningError as error:
        print(
            "로봇 열화상 모니터링이 이미 실행 중입니다. 기존 창을 사용하세요.\n"
            f"{error}",
            file=sys.stderr,
        )
        return 1
    except Exception as error:
        _report_startup_error(root, error)
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(run())
