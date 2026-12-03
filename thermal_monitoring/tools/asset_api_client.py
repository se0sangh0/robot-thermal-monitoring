"""Legacy asset client; the local-settings backend no longer exposes this API."""

from __future__ import annotations

from dataclasses import dataclass

import requests


class AssetApiError(RuntimeError):
    """Raised when the asset hierarchy cannot be persisted by the backend."""


@dataclass(frozen=True)
class AssetRegistration:
    factory_id: int | None
    line_id: int | None
    robot_id: int
    camera_id: int


def _request(method: str, url: str, *, timeout: float, **kwargs) -> dict:
    try:
        response = requests.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise AssetApiError(f"Backend API 연결 실패: {exc}") from exc
    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        try:
            error = response.json()
        except ValueError:
            error = {}
        detail = error.get("detail") if isinstance(error, dict) else None
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("reason") or detail.get("code")
        if not isinstance(detail, str) or not detail:
            detail = f"HTTP {response.status_code}"
        raise AssetApiError(f"Backend 장비 저장 실패: {detail}") from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise AssetApiError("Backend가 올바른 JSON을 반환하지 않았습니다.") from exc
    if not isinstance(payload, dict):
        raise AssetApiError("Backend 응답 형식이 올바르지 않습니다.")
    if payload.get("status") == "error":
        raise AssetApiError(str(payload.get("error") or "Backend DB 저장 오류"))
    return payload


def register_asset_hierarchy(
    *,
    base_url: str,
    timeout: float,
    factory_name: str,
    line_name: str,
    robot_code: str,
    robot_name: str,
    camera_code: str,
    camera_ip: str,
    capture_mode: str = "both",
    normal_interval_sec: float = 30.0,
    warning_interval_sec: float = 5.0,
    factory_id: int | None = None,
    line_id: int | None = None,
    robot_id: int | None = None,
    camera_id: int | None = None,
) -> AssetRegistration:
    """Save the complete device in one backend transaction."""
    payload = _request(
        "POST",
        f"{base_url.rstrip('/')}/api/device",
        timeout=timeout,
        json={
            "factory_name": factory_name,
            "line_name": line_name,
            "robot_code": robot_code,
            "robot_name": robot_name,
            "camera_code": camera_code,
            "ip_address": camera_ip,
            "capture_mode": capture_mode,
            "normal_interval_sec": float(normal_interval_sec),
            "warning_interval_sec": float(warning_interval_sec),
            "enabled": True,
            "factory_id": factory_id,
            "line_id": line_id,
            "robot_id": robot_id,
            "camera_id": camera_id,
        },
    )
    if payload.get("status") != "created":
        raise AssetApiError("Backend 장비 저장 응답이 올바르지 않습니다.")
    try:
        saved_factory_id = int(payload["factory_id"])
        saved_line_id = int(payload["line_id"])
        saved_robot_id = int(payload["robot_id"])
        saved_camera_id = int(payload["camera_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AssetApiError("Backend 장비 저장 응답에 유효한 ID가 없습니다.") from exc
    if min(saved_factory_id, saved_line_id, saved_robot_id, saved_camera_id) <= 0:
        raise AssetApiError("Backend 장비 저장 응답에 유효한 ID가 없습니다.")
    if camera_id is not None and saved_camera_id != int(camera_id):
        raise AssetApiError("Backend가 기존 camera_id와 다른 ID를 반환했습니다.")
    return AssetRegistration(
        factory_id=saved_factory_id,
        line_id=saved_line_id,
        robot_id=saved_robot_id,
        camera_id=saved_camera_id,
    )
