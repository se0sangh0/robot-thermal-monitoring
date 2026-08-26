#!/usr/bin/env python3
"""Product dashboard entry point with desktop-safe crash reporting."""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import sys
import traceback


def _application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _prepare_desktop_environment() -> Path:
    root = _application_root()
    os.chdir(root)
    os.environ.setdefault("THERMOGUARD_CONFIG", str(root / "config.json"))
    os.environ.setdefault("THERMOGUARD_DASHBOARD_ENV", str(root / ".env"))
    os.environ.setdefault("THERMOGUARD_LOG_DIR", str(root / "logs"))
    return root


def _report_startup_error(root: Path, error: BaseException) -> None:
    details = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    log_path = root / "logs" / "startup-error.log"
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
        "ThermoGuard를 시작하지 못했습니다.\n\n"
        f"{type(error).__name__}: {error}\n\n"
        f"상세 오류: {log_path}"
    )
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "ThermoGuard 실행 오류", 0x10)
    except Exception:
        print(message, file=sys.stderr)


def run() -> int:
    root = _prepare_desktop_environment()
    try:
        from thermal_monitoring.tools.product_dashboard import main

        return int(main() or 0)
    except Exception as error:
        _report_startup_error(root, error)
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(run())
