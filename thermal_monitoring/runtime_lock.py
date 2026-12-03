"""Crash-safe process locks for factory and user-scoped dashboards.

The dashboard owns a camera, its dataset directory, and the alert path.  A
PID file alone is not safe here: it can be left behind after a crash.  The
advisory ``flock`` below is held by the process itself and is released by the
kernel when that process exits.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:  # The factory target is Linux.  Keep the import error explicit elsewhere.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on unsupported hosts
    fcntl = None


# This is intentionally *not* XDG_RUNTIME_DIR: that directory is per user and
# would allow two operator accounts to start competing dashboard instances on
# one host.  The factory tmpfiles rule creates both this file and its parent as
# root-owned objects before any dashboard starts.  The dashboard only opens
# this specific file; it never gets permission to replace it with a new lock.
#
# Keep this pre-rename path as a host-level compatibility ABI for the first
# renamed release. Canonical-root and legacy-root processes running this
# compatibility code must contend for the *same* inode; choosing a lock by
# whichever parent directory exists can split camera ownership.
DEFAULT_LOCK_PATH = Path("/run/thermoguard/dashboard.lock")
USER_LOCK_DIRECTORY = "robot-thermal-monitoring"
USER_LOCK_FILENAME = "dashboard.lock"


class DashboardAlreadyRunningError(RuntimeError):
    """Raised before UI/camera initialization when another dashboard owns it."""


class DashboardLockConfigurationError(RuntimeError):
    """Raised when the host-wide lock has not been safely provisioned."""


class DashboardRuntimeAuthorizationError(RuntimeError):
    """Raised when factory camera I/O is requested outside dashboard runtime."""


_dashboard_runtime_scope: ContextVar[bool] = ContextVar(
    "robot_thermal_monitoring_dashboard_runtime_scope",
    default=False,
)


@contextmanager
def dashboard_runtime_scope():
    """Authorize factory camera I/O while the dashboard owns the host lock.

    This is an operational guard, not a security sandbox against arbitrary
    local Python code.  It prevents a supported library import or forgotten
    script from accidentally becoming a second camera owner in a commissioned
    install.  The only production entry point establishes it immediately
    inside :class:`DashboardInstanceLock`.
    """

    token = _dashboard_runtime_scope.set(True)
    try:
        yield
    finally:
        _dashboard_runtime_scope.reset(token)


def dashboard_runtime_authorized() -> bool:
    """Return whether this thread is executing under the dashboard lock scope."""

    return _dashboard_runtime_scope.get()


def default_lock_path() -> Path:
    """Return the host-wide single-dashboard lock location.

    A caller that needs an isolated lock (for example, a unit test) can pass a
    path directly to :class:`DashboardInstanceLock`.  Environment overrides
    are deliberately not supported: a shell user could otherwise bypass the
    shared factory lock and start a second camera owner.
    """

    return DEFAULT_LOCK_PATH


def _secure_user_runtime_base(path: Path, uid: int) -> bool:
    """Whether an existing runtime root is a private directory for ``uid``."""

    try:
        info = path.lstat()
    except OSError:
        return False
    return bool(
        not stat.S_ISLNK(info.st_mode)
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == uid
        and not stat.S_IMODE(info.st_mode) & (stat.S_IWGRP | stat.S_IWOTH)
        and os.access(path, os.R_OK | os.W_OK | os.X_OK)
    )


def _prepare_user_lock_directory(base: Path, uid: int) -> Path:
    """Create and validate the private directory that owns the user lock."""

    if not base.is_absolute():
        raise DashboardLockConfigurationError(
            f"User dashboard lock base must be absolute: {base}"
        )
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise DashboardLockConfigurationError(
            f"Cannot create user dashboard state directory: {base}"
        ) from exc
    if not _secure_user_runtime_base(base, uid):
        raise DashboardLockConfigurationError(
            "User dashboard lock base must be a real directory owned by the "
            f"current account and not writable by other accounts: {base}"
        )

    lock_directory = base / USER_LOCK_DIRECTORY
    try:
        lock_directory.mkdir(mode=0o700, exist_ok=True)
        directory_stat = lock_directory.lstat()
    except OSError as exc:
        raise DashboardLockConfigurationError(
            f"Cannot create user dashboard lock directory: {lock_directory}"
        ) from exc
    if (
        stat.S_ISLNK(directory_stat.st_mode)
        or not stat.S_ISDIR(directory_stat.st_mode)
        or directory_stat.st_uid != uid
    ):
        raise DashboardLockConfigurationError(
            "User dashboard lock directory must be a real directory owned by "
            f"the current account: {lock_directory}"
        )
    try:
        os.chmod(lock_directory, 0o700)
    except OSError as exc:
        raise DashboardLockConfigurationError(
            f"Cannot protect user dashboard lock directory: {lock_directory}"
        ) from exc
    return lock_directory


def _absolute_environment_path(name: str) -> Path | None:
    """Return an absolute XDG path, ignoring unset or malformed values."""

    raw_value = os.environ.get(name, "").strip()
    if not raw_value:
        return None
    candidate = Path(raw_value)
    return candidate if candidate.is_absolute() else None


def default_user_lock_path() -> Path:
    """Return one stable per-user lock path for portable/source Linux runs.

    Prefer the standard ``/run/user/<uid>`` location so ordinary desktop and
    shell launches for one account cannot select different lock files.  A
    private XDG runtime directory is the fallback for non-standard sessions;
    headless sessions then use XDG state or the official state directory below
    the current home.  The application slug is fixed so legacy config selection
    cannot split the lock.
    """

    if fcntl is None or not hasattr(os, "getuid"):
        raise DashboardLockConfigurationError(
            "User dashboard locking requires POSIX flock support."
        )
    uid = os.getuid()
    runtime_candidates = (
        Path("/run/user") / str(uid),
        _absolute_environment_path("XDG_RUNTIME_DIR"),
    )
    for runtime_base in runtime_candidates:
        if runtime_base is not None and _secure_user_runtime_base(runtime_base, uid):
            return _prepare_user_lock_directory(runtime_base, uid) / USER_LOCK_FILENAME

    state_base = _absolute_environment_path("XDG_STATE_HOME")
    if state_base is None:
        state_base = Path.home() / ".local" / "state"
    return _prepare_user_lock_directory(state_base, uid) / USER_LOCK_FILENAME


def inspect_default_lock_provisioning() -> str | None:
    """Return a provisioning problem, or ``None`` when the factory lock is safe.

    The result is read-only so preflight can verify exactly the same host-wide
    lock contract enforced immediately before the dashboard opens Tk or reaches
    the camera.
    """

    path = DEFAULT_LOCK_PATH
    parent = path.parent
    try:
        parent_stat = parent.lstat()
    except OSError:
        return f"lock directory is not provisioned: {parent}"
    if stat.S_ISLNK(parent_stat.st_mode) or not stat.S_ISDIR(parent_stat.st_mode):
        return f"lock directory must be a real directory: {parent}"
    if parent_stat.st_uid != 0 or stat.S_IMODE(parent_stat.st_mode) & (
        stat.S_IWGRP | stat.S_IWOTH
    ):
        return "lock directory must be root-owned and not writable by group or others"

    try:
        file_stat = path.lstat()
    except OSError:
        return f"lock file is not provisioned: {path}"
    if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
        return f"lock file must be a real regular file: {path}"
    if file_stat.st_uid != 0 or stat.S_IMODE(file_stat.st_mode) & (
        stat.S_IWGRP | stat.S_IWOTH):
        return "lock file must be root-owned and not writable by group or others"
    if not os.access(parent, os.X_OK) or not os.access(path, os.R_OK):
        return "dashboard account lacks read/search access to the provisioned lock"
    return None


class DashboardInstanceLock:
    """Non-blocking, crash-safe lock held for one dashboard process."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_lock_path()
        self._fd: Optional[int] = None

    @property
    def acquired(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        if fcntl is None:  # pragma: no cover - factory deployment is Linux
            raise DashboardLockConfigurationError(
                "로봇 열화상 모니터링 dashboard lock requires Linux flock support."
            )

        factory_lock = self.path == DEFAULT_LOCK_PATH
        parent = self.path.parent
        if factory_lock:
            provisioning_problem = inspect_default_lock_provisioning()
            if provisioning_problem:
                raise DashboardLockConfigurationError(
                    "로봇 열화상 모니터링 dashboard lock is unsafe or unprovisioned: "
                    f"{provisioning_problem}. Install "
                    "deployment/tmpfiles.d/robot-thermal-monitoring.conf before starting the dashboard."
                )
        if parent.is_symlink() or not parent.is_dir():
            if factory_lock:
                message = (
                    "로봇 열화상 모니터링 dashboard lock directory is not provisioned: "
                    f"{parent}. Install deployment/tmpfiles.d/robot-thermal-monitoring.conf "
                    "before starting the dashboard."
                )
            else:
                message = (
                    "User dashboard lock directory is missing or unsafe: "
                    f"{parent}"
                )
            raise DashboardLockConfigurationError(message)
        if not factory_lock:
            parent_stat = parent.lstat()
            if (
                not hasattr(os, "getuid")
                or parent_stat.st_uid != os.getuid()
                or stat.S_IMODE(parent_stat.st_mode) & (stat.S_IWGRP | stat.S_IWOTH)
            ):
                raise DashboardLockConfigurationError(
                    "User dashboard lock directory must be private and owned by "
                    f"the current account: {parent}"
                )
        # The factory lock is a root-provisioned, read-only-to-dashboard file.
        # Exclusive flock works on a read-only descriptor on the local Linux
        # filesystem, and this prevents an operator account from unlinking or
        # rewriting the very lock used to prevent duplicate camera ownership.
        # Explicit paths remain writable/createable for isolated unit tests and
        # library callers; production code always uses DEFAULT_LOCK_PATH.
        flags = os.O_RDONLY if factory_lock else os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError as exc:
            if factory_lock:
                message = (
                    "Cannot open the root-provisioned 로봇 열화상 모니터링 dashboard lock. "
                    "Verify deployment/tmpfiles.d/robot-thermal-monitoring.conf and the "
                    f"dashboard account's read access to {self.path}."
                )
            else:
                message = (
                    "Cannot open the current user's 로봇 열화상 모니터링 dashboard "
                    f"lock: {self.path}."
                )
            raise DashboardLockConfigurationError(message) from exc
        try:
            file_stat = os.fstat(fd)
            if not stat.S_ISREG(file_stat.st_mode):
                raise DashboardLockConfigurationError(
                    f"로봇 열화상 모니터링 dashboard lock is not a regular file: {self.path}"
                )
            if factory_lock:
                file_mode = stat.S_IMODE(file_stat.st_mode)
                if file_stat.st_uid != 0 or file_mode & (stat.S_IWGRP | stat.S_IWOTH):
                    raise DashboardLockConfigurationError(
                        "로봇 열화상 모니터링 dashboard lock must be root-owned and not "
                        "writable by group or others"
                    )
            elif file_stat.st_uid != os.getuid():
                raise DashboardLockConfigurationError(
                    "User dashboard lock must be owned by the current account: "
                    f"{self.path}"
                )
            else:
                os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            owner = self._read_owner(fd)
            os.close(fd)
            suffix = f" (current owner: {owner})" if owner else ""
            scope = "this host" if factory_lock else "this Linux user account"
            raise DashboardAlreadyRunningError(
                f"로봇 열화상 모니터링 dashboard is already running for {scope}. "
                "Do not start a second instance; use the existing dashboard window."
                f"{suffix}"
            ) from exc
        except Exception:
            os.close(fd)
            raise

        self._fd = fd
        if factory_lock:
            # The file is intentionally immutable to the dashboard user.  PID
            # metadata is only a convenience, never worth weakening the lock.
            return
        metadata = {
            "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        encoded = (json.dumps(metadata, ensure_ascii=False) + "\n").encode("utf-8")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, encoded)
        os.fsync(fd)

    @staticmethod
    def _read_owner(fd: int) -> str:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 4096).decode("utf-8", errors="replace").strip()
            if not raw:
                return "unknown"
            value = json.loads(raw)
            pid = value.get("pid", "unknown")
            started_at = value.get("started_at", "unknown")
            return f"PID {pid}, started {started_at}"
        except Exception:
            return "unknown"

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> "DashboardInstanceLock":
        self.acquire()
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        self.release()
