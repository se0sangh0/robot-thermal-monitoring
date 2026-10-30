"""Single-instance lock that keeps a second dashboard from starting."""

import pytest

from thermal_monitoring import runtime_lock
from thermal_monitoring.runtime_lock import (
    DashboardAlreadyRunningError,
    DashboardInstanceLock,
)
from thermal_monitoring.tools import product_dashboard


def _acquire_and_release(path):
    lock = DashboardInstanceLock(path)
    lock.acquire()
    lock.release()


def test_second_lock_is_refused_until_first_is_released(tmp_path):
    path = tmp_path / "dashboard.lock"
    first = DashboardInstanceLock(path)
    first.acquire()
    try:
        with pytest.raises(DashboardAlreadyRunningError):
            DashboardInstanceLock(path).acquire()
    finally:
        first.release()

    _acquire_and_release(path)


def test_factory_mode_uses_shared_host_lock(monkeypatch):
    monkeypatch.setattr(product_dashboard, "factory_mode_enabled", lambda: True)

    assert product_dashboard._dashboard_lock_path() == runtime_lock.DEFAULT_LOCK_PATH


def test_development_checkout_uses_account_temp_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(product_dashboard, "factory_mode_enabled", lambda: False)
    monkeypatch.setattr(runtime_lock.tempfile, "gettempdir", lambda: str(tmp_path))

    path = product_dashboard._dashboard_lock_path()

    assert path.parent == tmp_path
    assert path.name.startswith("thermoguard-dashboard")


def test_main_refuses_second_dashboard_before_opening_ui(monkeypatch, tmp_path):
    path = tmp_path / "dashboard.lock"
    messages = []

    def fail_run():
        raise AssertionError("a second dashboard must not open its UI")

    monkeypatch.setattr(product_dashboard, "_dashboard_lock_path", lambda: path)
    monkeypatch.setattr(product_dashboard, "_show_startup_error", messages.append)
    monkeypatch.setattr(product_dashboard, "_run_dashboard", fail_run)

    running = DashboardInstanceLock(path)
    running.acquire()
    try:
        assert product_dashboard.main() == 1
    finally:
        running.release()

    assert len(messages) == 1
    assert "이미 실행 중" in messages[0]


def test_main_holds_lock_while_running_and_releases_after_close(monkeypatch, tmp_path):
    path = tmp_path / "dashboard.lock"
    runs = []

    def run_while_locked():
        with pytest.raises(DashboardAlreadyRunningError):
            DashboardInstanceLock(path).acquire()
        runs.append(True)

    monkeypatch.setattr(product_dashboard, "_dashboard_lock_path", lambda: path)
    monkeypatch.setattr(product_dashboard, "_run_dashboard", run_while_locked)

    assert product_dashboard.main() == 0
    assert runs == [True]
    _acquire_and_release(path)


def test_main_does_not_start_when_lock_cannot_be_prepared(monkeypatch, tmp_path):
    path = tmp_path / "missing" / "dashboard.lock"
    messages = []

    def fail_run():
        raise AssertionError("the dashboard must not start without its lock")

    monkeypatch.setattr(product_dashboard, "_dashboard_lock_path", lambda: path)
    monkeypatch.setattr(product_dashboard, "_show_startup_error", messages.append)
    monkeypatch.setattr(product_dashboard, "_run_dashboard", fail_run)

    assert product_dashboard.main() == 1
    assert len(messages) == 1
    assert "잠금을 준비하지 못해" in messages[0]
