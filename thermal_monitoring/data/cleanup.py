"""
cleanup.py - 불필요 데이터셋 정리 모듈

기록된 경로와 일치하는 오래된 Normal JPG/NPY 파일쌍을 삭제합니다.
공장 대시보드의 자동 타이머에서는 호출하지 않습니다. 백업 확인과 명시적인
dataset marker 생성 뒤 승인된 유지보수 절차에서만 사용합니다.

사용법 (import):
    from cleanup import run_cleanup, CleanupResult
    result = run_cleanup(retention_days=7, log_callback=print)

    # 승인된 유지보수에서 주기 판단이 필요한 경우:
    from cleanup import run_cleanup_if_due
    run_cleanup_if_due(save_dir=..., retention_days=7)

    # 승인된 유지보수에서 Normal 쌍 제거가 필요한 경우:
    from cleanup import remove_normal_pairs_if_due
    remove_normal_pairs_if_due(save_dir=...)

설정:
    config.json의 monitoring.cleanup_retention_days (기본 2일)
"""

import csv
import json
import os
import time
import stat
import tempfile
from datetime import datetime, timedelta
from dataclasses import dataclass, field

from ..logger import get_logger
from .metadata_format import CSV_HEADER, LIVE_SOURCE, capture_hashes, row_hash

_logger = get_logger("data.cleanup")

_DEFAULT_RETENTION_DAYS = 2
_DATASET_MARKER = ".robot-thermal-monitoring-dataset"
_LEGACY_DATASET_MARKER = ".thermoguard-dataset"
_REPOSITORY_ROOT = os.path.realpath(
    os.path.join(os.path.dirname(__file__), os.pardir, os.pardir)
)
_HOME_DIRECTORY = os.path.realpath(os.path.expanduser("~"))


class DatasetSafetyError(ValueError):
    """Raised when a directory is not safe to mark as an application dataset."""


def _resolve_dataset_path(path: str | os.PathLike[str]) -> str:
    """Resolve a user-supplied dataset path without following it during scans."""
    try:
        raw_path = os.fspath(path)
        if not isinstance(raw_path, str):
            raise TypeError("dataset path must be text")
        if not raw_path:
            raise ValueError("empty dataset path")
        return os.path.realpath(os.path.abspath(os.path.expanduser(raw_path)))
    except (TypeError, ValueError) as exc:
        raise DatasetSafetyError("dataset path must be a non-empty filesystem path") from exc


def _unsafe_dataset_reason(path: str) -> str | None:
    """Return the reason ``path`` must never be used as a cleanup target."""
    if path == os.path.sep:
        return "filesystem root is never a valid dataset directory"
    if path == _HOME_DIRECTORY:
        return "the current user's home directory is never a valid dataset directory"
    if path == _REPOSITORY_ROOT:
        return "the 로봇 열화상 모니터링 repository root is never a valid dataset directory"
    if os.path.ismount(path):
        return "a filesystem mount root is never a valid dataset directory"
    if not os.path.isdir(path):
        return "target directory does not exist"
    return None


def _marker_reason(path: str) -> str | None:
    """Return a refusal reason unless ``path`` has a regular dataset marker file."""
    for marker_name in (_DATASET_MARKER, _LEGACY_DATASET_MARKER):
        marker_path = os.path.join(path, marker_name)
        try:
            marker_stat = os.lstat(marker_path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            return f"cannot verify dataset marker '{marker_name}': {exc}"
        if not stat.S_ISREG(marker_stat.st_mode):
            return f"dataset marker '{marker_name}' must be a regular file"
        return None
    return f"missing explicit dataset marker '{_DATASET_MARKER}'"


def _approved_dataset_dir(save_dir: str | os.PathLike[str]) -> tuple[str | None, str | None]:
    """Resolve and validate a directory before any destructive dataset operation."""
    try:
        resolved = _resolve_dataset_path(save_dir)
    except DatasetSafetyError as exc:
        return None, str(exc)

    reason = _unsafe_dataset_reason(resolved)
    if reason:
        return None, reason
    reason = _marker_reason(resolved)
    if reason:
        return None, reason
    return resolved, None


def initialize_dataset_marker(path: str | os.PathLike[str]) -> str:
    """Explicitly mark an existing safe directory as eligible for dataset cleanup.

    This helper is deliberately never called by normal capture or cleanup flows.
    An operator must run it for the intended dataset directory before destructive
    retention jobs are allowed to remove files.
    """
    resolved = _resolve_dataset_path(path)
    reason = _unsafe_dataset_reason(resolved)
    if reason:
        raise DatasetSafetyError(f"Refused to mark '{resolved}': {reason}")

    marker_path = os.path.join(resolved, _DATASET_MARKER)
    marker_reason = _marker_reason(resolved)
    if marker_reason is None:
        for marker_name in (_DATASET_MARKER, _LEGACY_DATASET_MARKER):
            existing = os.path.join(resolved, marker_name)
            try:
                if stat.S_ISREG(os.lstat(existing).st_mode):
                    return existing
            except FileNotFoundError:
                continue
    if not marker_reason.startswith("missing explicit dataset marker"):
        raise DatasetSafetyError(f"Refused to mark '{resolved}': {marker_reason}")

    fd, temporary_marker = tempfile.mkstemp(
        prefix=f".{_DATASET_MARKER}.",
        dir=resolved,
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("로봇 열화상 모니터링 dataset cleanup marker\n")
            stream.flush()
            os.fsync(stream.fileno())
        # os.replace makes the completed marker visible atomically.
        os.replace(temporary_marker, marker_path)
    except Exception:
        try:
            os.unlink(temporary_marker)
        except FileNotFoundError:
            pass
        raise
    return marker_path


@dataclass
class CleanupResult:
    removed_pairs: int = 0          # 삭제된 Normal JPG+NPY 쌍
    preserved_alarms: int = 0       # Warning/Critical 이력으로 보존된 쌍
    removed_orphan_npy: int = 0     # JPG 없는 NPY
    removed_orphan_jpg: int = 0     # NPY 없는 JPG
    removed_overlay: int = 0        # 대응 쌍 없는 오버레이
    freed_bytes: int = 0            # 확보된 디스크 공간
    errors: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    refused: bool = False           # 안전 대상 검증 실패로 작업 자체를 거부했는지


def _log(msg: str, log_callback=None, messages: list[str] | None = None):
    if log_callback:
        log_callback(msg)
    else:
        print(msg)
    if messages is not None:
        messages.append(msg)


def _refuse_cleanup(
    result: CleanupResult,
    operation: str,
    save_dir: str | os.PathLike[str],
    reason: str,
    log_callback=None,
    *,
    guidance: str = (
        "Initialize the intended dataset explicitly with "
        "initialize_dataset_marker(path) before enabling destructive cleanup."
    ),
) -> CleanupResult:
    """Report a refusal before a cleanup operation can scan or remove files."""
    message = f"[cleanup] REFUSED {operation} for '{save_dir}': {reason}. {guidance}"
    result.refused = True
    result.errors.append(message)
    _logger.error("%s", message)
    _log(message, log_callback, result.messages)
    return result


def _parse_timestamp_from_filename(filename: str) -> datetime | None:
    """파일명에서 14자리 타임스탬프 파싱 (YYYYMMDDHHMMSS)"""
    base = os.path.basename(filename)
    name = os.path.splitext(base)[0]
    name = name.replace("_thermal", "").replace("_visual", "").replace("_overlay", "")
    timestamp = name[:14]
    if len(timestamp) == 14 and timestamp.isdigit():
        try:
            return datetime.strptime(timestamp, "%Y%m%d%H%M%S")
        except ValueError:
            pass
    return None


def _load_metadata_bases(save_dir: str) -> tuple[dict[str, tuple[str, str, dict]], set[str]]:
    """Return intact live Normal rows and alarm IDs; legacy rows cannot authorize deletion."""
    csv_path = os.path.join(save_dir, "metadata.csv")
    try:
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.reader(f, strict=True)
            headers = next(reader, None)
            required = ("image_id", "alarm_level", "image_path", "thermal_path")
            if not headers or any(headers.count(name) != 1 for name in required):
                raise ValueError("metadata.csv must contain unique ID, alarm and path columns")
            indices = {name: headers.index(name) for name in required}
            records: dict[str, list[tuple[str, str, str, bool, object]]] = {}
            for row in reader:
                if not row:
                    continue
                if len(row) != len(headers) or not row[indices["image_id"]].strip():
                    raise ValueError("metadata.csv contains a malformed row")
                image_id = row[indices["image_id"]].strip()
                trusted = False
                hashes = None
                if headers == CSV_HEADER and row[-3] == LIVE_SOURCE and row[-1] == row_hash(row[:-1]):
                    try:
                        snapshot = json.loads(row[-2])
                        hashes = snapshot.get("capture_hashes") if isinstance(snapshot, dict) else None
                        trusted = (
                            isinstance(snapshot, dict)
                            and snapshot.get("camera_code") == row[headers.index("camera_id")]
                            and snapshot.get("robot_code") == row[headers.index("robot_id")]
                            and isinstance(snapshot.get("policy"), dict)
                            and isinstance(snapshot.get("rois"), list)
                            and bool(snapshot["rois"])
                            and isinstance(snapshot.get("roi_bounds"), list)
                            and len(snapshot["roi_bounds"]) == 4
                            and isinstance(hashes, dict)
                            and set(hashes) == {"thermal_jpg", "thermal_npy"}
                            and all(isinstance(value, str) and len(value) == 64
                                    and all(char in "0123456789abcdef" for char in value)
                                    for value in hashes.values())
                        )
                    except (ValueError, TypeError):
                        trusted = False
                record = (row[indices["alarm_level"]].strip(),
                          row[indices["image_path"]], row[indices["thermal_path"]], trusted, hashes)
                records.setdefault(image_id, []).append(record)
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        raise ValueError(f"metadata.csv cannot be safely read ({type(exc).__name__})") from exc

    normal = {}
    alarms = set()
    for image_id, entries in records.items():
        if any(status in {"Warning", "Critical"} for status, _, _, _, _ in entries):
            alarms.add(image_id)
        if len(entries) != 1:
            continue
        status, image_path, thermal_path, trusted, hashes = entries[0]
        if trusted and status == "Normal" and all(_safe_relative_path(p) for p in (image_path, thermal_path)):
            normal[image_id] = (image_path, thermal_path, hashes)
    return normal, alarms


def _safe_relative_path(path: str) -> bool:
    """Reject missing, absolute, drive-qualified and noncanonical metadata paths."""
    drive, _ = os.path.splitdrive(path)
    parts = path.replace("\\", "/").split("/")
    return bool(path) and not drive and not os.path.isabs(path) and all(
        part not in {"", ".", ".."} for part in parts
    )


def _verified_normal_bases(save_dir, records, thermal_jpgs, npys, visual_jpgs, ambiguous_bases):
    """Require the recorded pair and any visual file to belong to the same folder."""
    verified = set()
    for base, (image_path, thermal_path, _hashes) in records.items():
        if base in ambiguous_bases or base not in thermal_jpgs or base not in npys:
            continue
        jpg, npy = thermal_jpgs[base], npys[base]
        paths = [jpg, npy]
        if base in visual_jpgs:
            paths.append(visual_jpgs[base])
        if (os.path.relpath(jpg, save_dir) != image_path
                or os.path.relpath(npy, save_dir) != thermal_path
                or len({os.path.dirname(path) for path in paths}) != 1
                or any(not stat.S_ISREG(os.lstat(path).st_mode) for path in paths)):
            continue
        verified.add(base)
    return verified


def _get_file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _remove_pair(base, jpg, npy, result, log_callback, expected_hashes):
    """Count only files actually removed and report incomplete pairs explicitly."""
    try:
        matches = capture_hashes(jpg, npy) == expected_hashes
    except OSError as exc:
        result.errors.append(f"Cannot verify capture files for {base}: {exc}")
        _log(f"  PRESERVED {base}: capture files could not be verified", log_callback, result.messages)
        return
    if not matches:
        result.errors.append(f"Capture files changed since analysis: {base}")
        _log(f"  PRESERVED {base}: capture files changed since analysis", log_callback, result.messages)
        return
    removed = 0
    for path in (jpg, npy):
        size = _get_file_size(path)
        try:
            os.remove(path)
        except OSError as exc:
            result.errors.append(f"Failed to remove {path}: {exc}")
        else:
            result.freed_bytes += size
            removed += 1
    if removed == 2:
        result.removed_pairs += 1
        _log(f"  REMOVED {base}", log_callback, result.messages)
    else:
        state = "PARTIAL" if removed else "FAILED"
        _log(f"  {state} {base}: {removed}/2 files removed", log_callback, result.messages)


def _scan_recursive(save_dir: str):
    """재귀적으로 데이터셋 디렉토리를 스캔. dict 값은 전체 경로."""
    thermal_jpgs: dict[str, str] = {}
    npys: dict[str, str] = {}
    visual_jpgs: dict[str, str] = {}
    overlays: list[str] = []
    overlay_bases: set[str] = set()
    ambiguous_bases: set[str] = set()

    def record(paths: dict[str, str], base: str, path: str) -> None:
        if base in paths:
            ambiguous_bases.add(base)
        paths[base] = path

    def raise_scan_error(error: OSError) -> None:
        raise error

    for root, _dirs, files in os.walk(save_dir, onerror=raise_scan_error):
        for name in files:
            full = os.path.join(root, name)
            if name.endswith("_thermal.npy"):
                record(npys, name.replace("_thermal.npy", ""), full)
            elif name.endswith("_visual.jpg"):
                record(visual_jpgs, name.replace("_visual.jpg", ""), full)
            elif name.endswith("_overlay.jpg"):
                base = name.replace("_overlay.jpg", "")
                if base in overlay_bases:
                    ambiguous_bases.add(base)
                overlay_bases.add(base)
                overlays.append(full)
            elif name.endswith(".jpg"):
                record(thermal_jpgs, name.replace(".jpg", ""), full)
    return thermal_jpgs, npys, visual_jpgs, overlays, ambiguous_bases


def run_cleanup(
    save_dir: str | None = None,
    retention_days: int = _DEFAULT_RETENTION_DAYS,
    log_callback=None,
) -> CleanupResult:
    """
    오래된 파일과 고아 데이터를 정리합니다.

    삭제 대상:
      1. metadata에서 Normal로 확인된 오래된 JPG+NPY 쌍
    기록 경로와 일치하지 않는 파일 및 고아 파일은 보존합니다.
    """
    result = CleanupResult()

    if save_dir is None:
        try:
            from ..config import load_config, resolve_runtime_path
            save_dir = str(resolve_runtime_path(load_config().paths.dataset_dir))
        except Exception as exc:
            return _refuse_cleanup(
                result,
                "retention cleanup",
                "<configured dataset>",
                f"cannot resolve configured dataset ({type(exc).__name__}: {exc})",
                log_callback,
            )

    approved_save_dir, refusal_reason = _approved_dataset_dir(save_dir)
    if refusal_reason:
        return _refuse_cleanup(result, "retention cleanup", save_dir, refusal_reason, log_callback)
    save_dir = approved_save_dir

    if not os.path.isdir(save_dir):
        _logger.info("Skip cleanup: '%s' not found", save_dir)
        _log(f"[cleanup] '{save_dir}' not found — skipping.", log_callback, result.messages)
        return result

    cutoff = datetime.now() - timedelta(days=retention_days)

    _log(f"[cleanup] Retention: {retention_days} days (cutoff: {cutoff.strftime('%Y-%m-%d %H:%M')})",
         log_callback, result.messages)
    _log(f"[cleanup] Scanning: {save_dir}", log_callback, result.messages)

    try:
        normal_records, alarm_bases = _load_metadata_bases(save_dir)
    except ValueError as exc:
        return _refuse_cleanup(
            result, "retention cleanup", save_dir, str(exc), log_callback,
            guidance="Review metadata.csv before running cleanup.",
        )

    try:
        thermal_jpgs, npys, visual_jpgs, overlays, ambiguous_bases = _scan_recursive(save_dir)
    except OSError as exc:
        return _refuse_cleanup(
            result, "retention cleanup", save_dir, f"cannot scan dataset ({type(exc).__name__})",
            log_callback, guidance="Check dataset access before running cleanup.",
        )
    try:
        normal_bases = _verified_normal_bases(
            save_dir, normal_records, thermal_jpgs, npys, visual_jpgs, ambiguous_bases
        )
    except OSError as exc:
        return _refuse_cleanup(
            result, "retention cleanup", save_dir, f"cannot verify files ({type(exc).__name__})",
            log_callback, guidance="Check dataset access before running cleanup.",
        )
    if ambiguous_bases:
        _log(f"[cleanup] Preserved {len(ambiguous_bases)} duplicated image ID(s)",
             log_callback, result.messages)

    # 1. 오래된 Normal 쌍만 삭제 (Warning/Critical 및 미확인 이력 보존)
    paired = set(thermal_jpgs.keys()) & set(npys.keys())
    old_normal = []
    for base in paired:
        ts = _parse_timestamp_from_filename(base)
        if ts and ts < cutoff and base in normal_bases:
            old_normal.append(base)

    unknown_bases = paired - normal_bases - alarm_bases
    if unknown_bases:
        _log(f"[cleanup] Preserved {len(unknown_bases)} pair(s) with missing, unclear, or mismatched metadata",
             log_callback, result.messages)

    old_alarm_skipped = 0
    for base in paired:
        ts = _parse_timestamp_from_filename(base)
        if ts and ts < cutoff and base in alarm_bases:
            old_alarm_skipped += 1

    if old_alarm_skipped > 0:
        result.preserved_alarms = old_alarm_skipped
        _log(f"[cleanup] Skipped {old_alarm_skipped} expired pair(s) with Warning/Critical history",
             log_callback, result.messages)
        _logger.info("cleanup: skipped %d expired pair(s) with alarm history", old_alarm_skipped)

    if old_normal:
        _log(f"[cleanup] Removing {len(old_normal)} expired Normal pair(s)...", log_callback, result.messages)
        for base in old_normal:
            _remove_pair(base, thermal_jpgs[base], npys[base], result, log_callback, normal_records[base][2])

    # CSV에는 오버레이 경로가 없고 고아 파일은 쌍을 입증할 수 없으므로 보존한다.
    orphan_npy = set(npys) - set(thermal_jpgs)
    orphan_jpg = set(thermal_jpgs) - set(npys)
    if orphan_npy or orphan_jpg or overlays:
        _log(
            f"[cleanup] Preserved {len(orphan_npy) + len(orphan_jpg)} orphan file(s) "
            f"and {len(overlays)} overlay(s)",
            log_callback, result.messages,
        )

    # 빈 서브디렉토리 정리 (날짜/블록 폴더)
    _remove_empty_subdirs(save_dir, log_callback, result.messages)

    # 오류 로그
    for err in result.errors:
        _log(f"[cleanup] ERROR: {err}", log_callback, result.messages)

    freed_mb = result.freed_bytes / (1024 * 1024)
    summary = (
        f"[cleanup] {'Completed with errors' if result.errors else 'Done'} — "
        f"Normal pairs removed: {result.removed_pairs}, "
        f"alarm history preserved: {result.preserved_alarms}, "
        f"orphan NPY: {result.removed_orphan_npy}, "
        f"orphan JPG: {result.removed_orphan_jpg}, "
        f"orphan overlay: {result.removed_overlay}, "
        f"freed: {freed_mb:.1f} MB"
    )
    _log(summary, log_callback, result.messages)

    return result


# ════════════════════════════════════════════════════════════
# 12시간 Normal 쌍 제거 프로브
# ════════════════════════════════════════════════════════════

_last_normal_removal_time: float = 0.0
_NORMAL_REMOVAL_INTERVAL_SEC = 12 * 3600  # 12시간


def run_remove_normal_pairs(
    save_dir: str | None = None,
    log_callback=None,
) -> CleanupResult:
    """Normal 상태인 thermal JPG + NPY 쌍을 삭제하고 visual JPG는 보존한다.
    
    metadata에서 Normal로 확인된 쌍만 제거한다.
    Warning/Critical, 미확인, 상충 이력이 있는 쌍은 보존한다.
    """
    result = CleanupResult()

    if save_dir is None:
        try:
            from ..config import load_config, resolve_runtime_path
            save_dir = str(resolve_runtime_path(load_config().paths.dataset_dir))
        except Exception as exc:
            return _refuse_cleanup(
                result,
                "Normal-pair cleanup",
                "<configured dataset>",
                f"cannot resolve configured dataset ({type(exc).__name__}: {exc})",
                log_callback,
            )

    approved_save_dir, refusal_reason = _approved_dataset_dir(save_dir)
    if refusal_reason:
        return _refuse_cleanup(result, "Normal-pair cleanup", save_dir, refusal_reason, log_callback)
    save_dir = approved_save_dir

    if not os.path.isdir(save_dir):
        _logger.info("Skip normal-pair removal: '%s' not found", save_dir)
        return result

    try:
        normal_records, alarm_bases = _load_metadata_bases(save_dir)
    except ValueError as exc:
        return _refuse_cleanup(
            result, "Normal-pair cleanup", save_dir, str(exc), log_callback,
            guidance="Review metadata.csv before running cleanup.",
        )
    try:
        thermal_jpgs, npys, visual_jpgs, _overlays, ambiguous_bases = _scan_recursive(save_dir)
    except OSError as exc:
        return _refuse_cleanup(
            result, "Normal-pair cleanup", save_dir, f"cannot scan dataset ({type(exc).__name__})",
            log_callback, guidance="Check dataset access before running cleanup.",
        )
    try:
        confirmed_normal = _verified_normal_bases(
            save_dir, normal_records, thermal_jpgs, npys, visual_jpgs, ambiguous_bases
        )
    except OSError as exc:
        return _refuse_cleanup(
            result, "Normal-pair cleanup", save_dir, f"cannot verify files ({type(exc).__name__})",
            log_callback, guidance="Check dataset access before running cleanup.",
        )
    if ambiguous_bases:
        _log(f"[cleanup] Preserved {len(ambiguous_bases)} duplicated image ID(s)",
             log_callback, result.messages)
    paired = set(thermal_jpgs.keys()) & set(npys.keys())

    normal_bases = sorted(paired & confirmed_normal)
    unknown_bases = paired - confirmed_normal - alarm_bases
    result.preserved_alarms = len(alarm_bases & paired)
    if unknown_bases:
        _log(f"[cleanup] Preserved {len(unknown_bases)} pair(s) with missing, unclear, or mismatched metadata",
             log_callback, result.messages)
    if not normal_bases:
        _log(
            f"[cleanup] No confirmed Normal pairs to remove; "
            f"preserved {result.preserved_alarms} alarm pair(s).",
            log_callback,
            result.messages,
        )
        return result

    _log(f"[cleanup] Normal-pair cleanup: removing {len(normal_bases)} Normal pair(s), "
         f"preserving {len(alarm_bases & paired)} alarm pair(s).",
         log_callback, result.messages)
    _logger.info("normal-pair cleanup: %d Normal pairs to remove, %d alarm pairs preserved",
                 len(normal_bases), len(alarm_bases & paired))

    for base in normal_bases:
        _remove_pair(base, thermal_jpgs[base], npys[base], result, log_callback, normal_records[base][2])

    for err in result.errors:
        _log(f"[cleanup] ERROR: {err}", log_callback, result.messages)

    # 빈 서브디렉토리 정리
    _remove_empty_subdirs(save_dir, log_callback, result.messages)

    freed_mb = result.freed_bytes / (1024 * 1024)
    status = "completed with errors" if result.errors else "done"
    _log(f"[cleanup] Normal-pair removal {status} — {result.removed_pairs} pairs, "
         f"freed: {freed_mb:.1f} MB",
         log_callback, result.messages)

    return result


def remove_normal_pairs_if_due(
    save_dir: str | None = None,
    log_callback=None,
) -> CleanupResult | None:
    """마지막 Normal 쌍 제거로부터 12시간 이상 지났으면 실행. 그렇지 않으면 None."""
    global _last_normal_removal_time
    now = time.time()
    if (now - _last_normal_removal_time) < _NORMAL_REMOVAL_INTERVAL_SEC:
        return None
    result = run_remove_normal_pairs(save_dir=save_dir, log_callback=log_callback)
    if not result.refused and not result.errors:
        _last_normal_removal_time = now
    return result


# ════════════════════════════════════════════════════════════
# 빈 서브디렉토리 정리 헬퍼
# ════════════════════════════════════════════════════════════

def _remove_empty_subdirs(save_dir: str, log_callback=None, messages: list[str] | None = None):
    """날짜/블록 서브디렉토리 중 빈 폴더를 삭제 (root save_dir과 overlay 제외)."""
    try:
        removed = 0
        for root, dirs, files in os.walk(save_dir, topdown=False):
            if root == save_dir or os.path.basename(root) == "overlay":
                continue
            if not files and not dirs:
                try:
                    os.rmdir(root)
                    removed += 1
                except OSError:
                    pass
        if removed > 0:
            _log(f"[cleanup] Removed {removed} empty subdirector{'y' if removed == 1 else 'ies'}",
                 log_callback, messages)
    except OSError:
        pass


# ════════════════════════════════════════════════════════════
# 백그라운드 모드 — 호출 시점 기준으로 주기적 정리
# ════════════════════════════════════════════════════════════

_last_cleanup_time: float = 0.0
_CLEANUP_INTERVAL_SEC = 900.0  # 15분


def run_cleanup_if_due(
    save_dir: str | None = None,
    retention_days: int = _DEFAULT_RETENTION_DAYS,
    log_callback=None,
) -> CleanupResult | None:
    """
    마지막 정리로부터 CLEANUP_INTERVAL_SEC 이상 지났으면 정리 실행.
    그렇지 않으면 None 반환 (건너뜀).
    """
    global _last_cleanup_time
    now = time.time()
    if (now - _last_cleanup_time) < _CLEANUP_INTERVAL_SEC:
        return None
    result = run_cleanup(save_dir=save_dir, retention_days=retention_days, log_callback=log_callback)
    if not result.refused and not result.errors:
        _last_cleanup_time = now
    return result
