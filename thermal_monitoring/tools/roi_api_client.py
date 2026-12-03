"""Legacy ROI client; the local-settings backend no longer exposes this API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import requests


class RoiApiError(RuntimeError):
    """Raised when an ROI cannot be synchronized through the backend API."""


@dataclass(frozen=True)
class RoiSyncResult:
    camera_id: int
    created: int
    unchanged: int


def _json(response) -> dict:
    try:
        payload = response.json()
    except ValueError as exc:
        raise RoiApiError("백엔드가 올바른 JSON 응답을 반환하지 않았습니다.") from exc
    if isinstance(payload, dict) and payload.get("status") == "error":
        raise RoiApiError(str(payload.get("error") or "백엔드 처리 오류"))
    if not isinstance(payload, dict):
        raise RoiApiError("백엔드 응답 형식이 올바르지 않습니다.")
    return payload


def _get(base_url: str, path: str, timeout: float) -> dict:
    try:
        response = requests.get(f"{base_url.rstrip('/')}{path}", timeout=timeout)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RoiApiError(f"백엔드 API 연결 실패: {exc}") from exc
    return _json(response)


def _post(base_url: str, path: str, payload: dict, timeout: float) -> dict:
    try:
        response = requests.post(
            f"{base_url.rstrip('/')}{path}",
            json=payload,
            timeout=timeout,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RoiApiError(f"ROI DB 저장 요청 실패: {exc}") from exc
    return _json(response)


def resolve_camera_id(
    base_url: str,
    camera_code: str,
    camera_ip: str,
    *,
    timeout: float = 5.0,
) -> int:
    """Resolve the DB integer camera_id from the GUI code or camera IP."""
    payload = _get(base_url, "/api/cameras", timeout)
    cameras = payload.get("cameras", [])
    if not isinstance(cameras, list):
        raise RoiApiError("카메라 조회 응답에 cameras 목록이 없습니다.")

    wanted_code = str(camera_code).strip()
    wanted_ip = str(camera_ip).strip()
    matches = []
    for camera in cameras:
        if not isinstance(camera, dict):
            continue
        if (
            wanted_code
            and str(camera.get("camera_code", "")).strip() == wanted_code
        ) or (
            wanted_ip
            and str(camera.get("ip_address", "")).strip() == wanted_ip
        ):
            matches.append(camera)

    camera_ids = {
        int(camera["camera_id"])
        for camera in matches
        if camera.get("camera_id") is not None
    }
    if len(camera_ids) == 1:
        return camera_ids.pop()
    if len(camera_ids) > 1:
        raise RoiApiError(
            "camera_code와 IP가 서로 다른 DB 카메라를 가리킵니다. "
            "자동 선택을 중단합니다."
        )

    raise RoiApiError(
        f"DB에서 카메라를 찾지 못했습니다. camera_code={wanted_code}, ip={wanted_ip}"
    )


def _active_rois(rows: object, camera_id: int) -> list[dict]:
    if not isinstance(rows, list):
        raise RoiApiError("ROI 조회 응답에 rois 목록이 없습니다.")
    active = []
    ids = set()
    for row in rows:
        if not isinstance(row, dict):
            raise RoiApiError("ROI 조회 결과가 올바르지 않습니다.")
        try:
            row_camera = int(row["camera_id"])
            roi_id = int(row["roi_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RoiApiError("ROI 조회 결과의 DB ID가 올바르지 않습니다.") from exc
        if row_camera != camera_id or not row.get("enabled", True):
            continue
        if roi_id <= 0 or roi_id in ids:
            raise RoiApiError("활성 ROI의 DB ID가 올바르지 않습니다.")
        ids.add(roi_id)
        active.append(row)
    return active


def _matching_active_rois(active: list[dict], desired: list[dict]) -> dict[str, int] | None:
    if len(active) != len(desired):
        return None
    rows_by_name = {row.get("roi_name"): row for row in active}
    if len(rows_by_name) != len(active):
        return None
    result = {}
    for roi in desired:
        row = rows_by_name.get(roi["roi_name"])
        if row is None:
            return None
        try:
            if any(int(row[key]) != roi[key] for key in ("x1", "y1", "x2", "y2")):
                return None
            result[roi["roi_name"]] = int(row["roi_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RoiApiError("ROI 조회 결과의 좌표 또는 ID가 올바르지 않습니다.") from exc
    return result


def sync_rois(
    base_url: str,
    camera_code: str,
    camera_ip: str,
    rois: Iterable,
    *,
    timeout: float = 5.0,
    database_camera_id: int | None = None,
) -> tuple[RoiSyncResult, dict[str, int]]:
    """Synchronize one camera's complete ROI set in a single DB transaction."""
    rois = list(rois)
    if not rois:
        raise RoiApiError("ROI를 하나 이상 지정하세요.")
    desired = []
    names = set()
    for roi in rois:
        if not isinstance(roi.name, str) or not roi.name.strip():
            raise RoiApiError("ROI 이름을 입력하세요.")
        name = roi.name.strip()
        if roi.name != name:
            raise RoiApiError(f"ROI 이름의 앞뒤 공백을 제거하세요: {roi.name!r}")
        if name.casefold() in names:
            raise RoiApiError(f"중복된 ROI 이름입니다: {name}")
        names.add(name.casefold())
        try:
            x1, y1, x2, y2 = int(roi.x1), int(roi.y1), int(roi.x2), int(roi.y2)
        except (AttributeError, TypeError, ValueError) as exc:
            raise RoiApiError(f"ROI 좌표가 올바르지 않습니다: {name}") from exc
        if x1 < 0 or y1 < 0 or x1 >= x2 or y1 >= y2:
            raise RoiApiError(f"ROI 좌표가 올바르지 않습니다: {name}")
        desired.append({"roi_name": name, "x1": x1, "y1": y1, "x2": x2, "y2": y2})

    camera_id = (
        int(database_camera_id)
        if database_camera_id is not None
        else resolve_camera_id(base_url, camera_code, camera_ip, timeout=timeout)
    )
    before = _active_rois(_get(base_url, "/api/rois", timeout).get("rois"), camera_id)
    batch = {
        "camera_id": camera_id,
        "expected_active_roi_ids": sorted(int(row["roi_id"]) for row in before),
        "rois": desired,
    }
    try:
        response = _post(base_url, "/api/rois/sync", batch, timeout)
        roi_ids = response.get("roi_ids")
        if response.get("status") != "updated" or not isinstance(roi_ids, dict):
            raise RoiApiError("ROI 일괄 저장 응답이 올바르지 않습니다.")
        if set(roi_ids) != {roi["roi_name"] for roi in desired}:
            raise RoiApiError("ROI 일괄 저장 응답의 이름이 일치하지 않습니다.")
        roi_id_map = {name: int(value) for name, value in roi_ids.items()}
        if any(value <= 0 for value in roi_id_map.values()) or len(set(roi_id_map.values())) != len(roi_id_map):
            raise RoiApiError("ROI 일괄 저장 응답의 DB ID가 올바르지 않습니다.")
        created = int(response["created"])
        unchanged = int(response["unchanged"])
        if created < 0 or unchanged < 0 or created + unchanged != len(desired):
            raise RoiApiError("ROI 일괄 저장 응답의 건수가 올바르지 않습니다.")
    except (RoiApiError, KeyError, TypeError, ValueError) as exc:
        # A lost response can follow a committed transaction. Read back the
        # complete active set before deciding whether local settings may advance.
        try:
            after = _active_rois(_get(base_url, "/api/rois", timeout).get("rois"), camera_id)
            roi_id_map = _matching_active_rois(after, desired)
        except (RoiApiError, KeyError, TypeError, ValueError) as read_exc:
            raise RoiApiError(
                "ROI 저장 결과를 확인할 수 없습니다. DB 반영 여부를 확인한 뒤 다시 시도하세요."
            ) from read_exc
        if roi_id_map is None:
            raise RoiApiError(
                "ROI 저장 요청이 완료되지 않았거나 DB 활성 영역이 요청과 다릅니다. "
                "DB 상태를 확인한 뒤 다시 시도하세요."
            ) from exc
        previous_ids = {int(row["roi_id"]) for row in before}
        unchanged = sum(roi_id in previous_ids for roi_id in roi_id_map.values())
        created = len(roi_id_map) - unchanged

    return RoiSyncResult(camera_id=camera_id, created=created, unchanged=unchanged), roi_id_map
