"""Private, process-owned storage for temporary input bytes."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
import re
import shutil
import stat
import threading
from uuid import uuid4


_RUN_PREFIX = "image-transformer-run-"
_RUN_NAME_PATTERN = re.compile(r"^image-transformer-run-[0-9a-f]{32}$")
_RUN_SENTINEL = ".image-transformer-owned"
_RUN_SENTINEL_CONTENT = b"image-transformer transient input owner v1\n"
_LOCK_NAME = ".image-transformer-owner.lock"


class TransientInputError(RuntimeError):
    """Base error for private transient-input ownership."""


class TransientInputOwnershipError(TransientInputError):
    """The configured root is unsafe or owned by another serving process."""


class TransientInputOwner:
    """Own one private run directory below a configured temporary root.

    The configured root is never recursively removed. Only abandoned children
    with this module's run prefix and ownership sentinel are eligible for
    recovery, and a nonblocking file lock serializes that recovery with live
    serving processes.
    """

    def __init__(
        self,
        configured_root: str | Path,
        *,
        protected_roots: tuple[str | Path, ...] = (),
    ) -> None:
        raw_root = Path(configured_root).expanduser()
        if not raw_root.is_absolute():
            raw_root = Path.cwd() / raw_root
        self.configured_root = Path(os.path.abspath(raw_root))
        self._lock = threading.RLock()
        self._lock_fd: int | None = None
        self._run_root: Path | None = None
        self._allocations: set[Path] = set()
        self._closed = False

        self._validate_disjoint(protected_roots)
        self._prepare_root()
        self._acquire_guard()
        try:
            self._reclaim_abandoned_runs()
            self._run_root = self._create_run_directory()
        except Exception:
            self._release_guard()
            raise

    @property
    def run_root(self) -> Path:
        run_root = self._run_root
        if run_root is None:
            raise TransientInputOwnershipError("The transient input owner is not active.")
        return run_root

    def allocate(self) -> Path:
        """Create and register one private source directory."""
        with self._lock:
            if self._closed or self._lock_fd is None:
                raise TransientInputOwnershipError("The transient input owner is closed.")
            allocation = self.run_root / f"input-{uuid4().hex}"
            allocation.mkdir(mode=0o700)
            self._allocations.add(allocation)
            return allocation

    def release(self, allocation: str | Path) -> bool:
        """Idempotently retire and remove one allocation if it has no readers."""
        path = Path(allocation)
        with self._lock:
            if path.parent != self.run_root:
                return False
            if path not in self._allocations:
                return not self._path_exists(path)
            if not self._remove_directory(path):
                return False
            self._allocations.discard(path)
            return True

    def close(self) -> None:
        """Stop allocations and release the process guard."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            run_root = self._run_root
            if run_root is not None and not self._allocations:
                try:
                    children = {entry.name for entry in os.scandir(run_root)}
                except OSError:
                    children = set()
                if children == {_RUN_SENTINEL} and self._has_ownership_sentinel(run_root):
                    self._remove_owned_run(run_root)
            self._release_guard()

    def _validate_disjoint(self, protected_roots: tuple[str | Path, ...]) -> None:
        root = self.configured_root.resolve(strict=False)
        if root == Path(root.anchor):
            raise TransientInputOwnershipError("The transient input root cannot be a filesystem root.")
        for protected_value in protected_roots:
            protected_path = Path(protected_value).expanduser()
            if not protected_path.is_absolute():
                protected_path = Path.cwd() / protected_path
            protected = Path(os.path.abspath(protected_path)).resolve(strict=False)
            if root == protected or root in protected.parents or protected in root.parents:
                raise TransientInputOwnershipError(
                    "The transient input root must be disjoint from job and artifact roots."
                )

    def _prepare_root(self) -> None:
        root = self.configured_root
        if root.is_symlink():
            raise TransientInputOwnershipError("The transient input root cannot be a symbolic link.")
        try:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            info = root.lstat()
        except OSError as exc:
            raise TransientInputOwnershipError("The transient input root is not available.") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            raise TransientInputOwnershipError("The transient input root must be an owned directory.")
        if stat.S_IMODE(info.st_mode) & 0o022:
            raise TransientInputOwnershipError("The transient input root cannot be writable by other users.")

    def _acquire_guard(self) -> None:
        flags = os.O_CREAT | os.O_RDWR
        flags |= getattr(os, "O_NOFOLLOW", 0)
        lock_fd: int | None = None
        try:
            lock_fd = os.open(self.configured_root / _LOCK_NAME, flags, 0o600)
            info = os.fstat(lock_fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise TransientInputOwnershipError("The transient input owner lock is unsafe.")
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise TransientInputOwnershipError(
                    "Another serving process owns the transient input root."
                ) from exc
            self._lock_fd = lock_fd
            lock_fd = None
        except TransientInputOwnershipError:
            raise
        except OSError as exc:
            raise TransientInputOwnershipError("The transient input owner lock is unavailable.") from exc
        finally:
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass

    def _reclaim_abandoned_runs(self) -> None:
        try:
            entries = list(os.scandir(self.configured_root))
        except OSError as exc:
            raise TransientInputOwnershipError("The transient input root cannot be inspected.") from exc

        for entry in entries:
            if not _RUN_NAME_PATTERN.fullmatch(entry.name):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                continue
            run_path = self.configured_root / entry.name
            if not self._has_ownership_sentinel(run_path):
                continue
            if not self._remove_owned_run(run_path):
                raise TransientInputOwnershipError(
                    "An abandoned transient run could not be reclaimed safely."
                )

    def _create_run_directory(self) -> Path:
        run_path = self.configured_root / f"{_RUN_PREFIX}{uuid4().hex}"
        run_path.mkdir(mode=0o700)
        sentinel = run_path / _RUN_SENTINEL
        try:
            descriptor = os.open(
                sentinel,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(descriptor, "wb") as marker:
                marker.write(_RUN_SENTINEL_CONTENT)
                marker.flush()
                os.fsync(marker.fileno())
        except Exception:
            self._remove_directory(run_path)
            raise
        return run_path

    @staticmethod
    def _has_ownership_sentinel(run_path: Path) -> bool:
        sentinel = run_path / _RUN_SENTINEL
        try:
            run_info = run_path.lstat()
            if not stat.S_ISDIR(run_info.st_mode) or run_info.st_uid != os.geteuid():
                return False
            info = sentinel.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                return False
            descriptor = os.open(sentinel, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(descriptor, "rb") as marker:
                return marker.read(len(_RUN_SENTINEL_CONTENT) + 1) == _RUN_SENTINEL_CONTENT
        except OSError:
            return False

    def _remove_directory(self, path: Path) -> bool:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            return False
        try:
            shutil.rmtree(path)
        except OSError:
            return not self._path_exists(path)
        return not self._path_exists(path)

    def _remove_owned_run(self, run_path: Path) -> bool:
        """Remove run contents first so a failed retry keeps its sentinel."""
        if not self._has_ownership_sentinel(run_path):
            return False
        try:
            entries = list(os.scandir(run_path))
        except OSError:
            return False
        for entry in entries:
            if entry.name == _RUN_SENTINEL:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                return False
            child = Path(entry.path)
            if stat.S_ISDIR(info.st_mode):
                if not self._remove_directory(child):
                    return False
            else:
                try:
                    child.unlink()
                except FileNotFoundError:
                    continue
                except OSError:
                    return False

        try:
            remaining = {entry.name for entry in os.scandir(run_path)}
        except OSError:
            return False
        if remaining != {_RUN_SENTINEL}:
            return False
        try:
            (run_path / _RUN_SENTINEL).unlink()
            os.rmdir(run_path)
        except OSError:
            return not self._path_exists(run_path)
        return not self._path_exists(run_path)

    def _release_guard(self) -> None:
        lock_fd = self._lock_fd
        self._lock_fd = None
        if lock_fd is None:
            return
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass

    @staticmethod
    def _path_exists(path: Path) -> bool:
        try:
            path.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True


def safe_directory_size(
    path: str | Path,
    *,
    exclude_root_names: frozenset[str] = frozenset(),
) -> int | None:
    """Count regular bytes without following links, or report uncertainty."""
    root = Path(path)
    try:
        root_info = root.lstat()
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    if not stat.S_ISDIR(root_info.st_mode):
        return None

    total = 0
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            return None
        for entry in entries:
            if current == root and entry.name in exclude_root_names:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                return None
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
            elif stat.S_ISLNK(info.st_mode):
                total += info.st_size
            elif stat.S_ISDIR(info.st_mode):
                pending.append(Path(entry.path))
    return total
