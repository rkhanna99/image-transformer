"""Temporary, workspace-scoped storage for live preview source images."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import BinaryIO, Callable, Iterator
from uuid import uuid4

from PIL import Image, ImageOps

from services.image_intake import (
    DEFAULT_MAX_IMAGE_PIXELS,
    ImageIntakeInvalid,
    ImageIntakeTooLarge,
    effective_pixel_limit,
    inspect_image,
)
from services.transient_inputs import TransientInputOwner, safe_directory_size

logger = logging.getLogger("image_transformer.previews.sources")

DEFAULT_IDLE_TTL_SECONDS = 30 * 60
DEFAULT_MAX_SOURCE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_SOURCE_PIXELS = DEFAULT_MAX_IMAGE_PIXELS
DEFAULT_MAX_TOTAL_BYTES = 1024 * 1024 * 1024
DEFAULT_MAX_SOURCE_COUNT = 20
DEFAULT_DISPLAY_MAX_EDGE = 1200
_UPLOAD_CHUNK_BYTES = 1024 * 1024
_SOURCE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


class _ReservedImageWriter:
    """Reserve derivative bytes before Pillow writes them to disk."""

    def __init__(self, store: "PreviewSourceStore", destination, source_id: str):
        self._store = store
        self._destination = destination
        self._source_id = source_id
        self.reserved_bytes = 0

    def write(self, data: bytes) -> int:
        size = len(data)
        with self._store._lock:
            self._store._make_room(
                size,
                excluded_source_ids={self._source_id},
                enforce_source_count=False,
            )
            self._store._reserved_bytes += size
            self.reserved_bytes += size
        start = None
        try:
            start = self._destination.tell()
            written = self._destination.write(data)
        except Exception:
            try:
                written = max(0, self._destination.tell() - start) if start is not None else 0
            except Exception:
                written = 0
            self.release(size - min(size, max(0, written)))
            raise
        if written != size:
            self.release(size - max(0, written))
        return written

    def release(self, size: int) -> None:
        if size <= 0:
            return
        with self._store._lock:
            self._store._reserved_bytes -= size
            self.reserved_bytes -= size

    def flush(self) -> None:
        self._destination.flush()

    def tell(self) -> int:
        return self._destination.tell()


class PreviewSourceError(Exception):
    """Base error for temporary preview-source operations."""


class PreviewSourceNotFound(PreviewSourceError):
    """The source is missing, expired, or belongs to another workspace."""


class PreviewSourceTooLarge(PreviewSourceError):
    """The uploaded source exceeds its configured byte or pixel limit."""


class PreviewSourceInvalid(PreviewSourceError):
    """The uploaded file is not a supported, readable image."""


class PreviewSourceCapacity(PreviewSourceError):
    """Temporary preview storage is at its configured capacity."""


@dataclass
class PreviewSource:
    source_id: str
    owner_hash: str
    directory: Path
    original_path: Path
    original_filename: str
    byte_size: int
    sha256: str
    width: int
    height: int
    image_format: str
    created_at: float
    last_accessed_at: float
    expires_at: float
    active_leases: int = 0
    release_requested: bool = False
    display_path: Path | None = None
    pending_display_bytes: int = 0
    display_lock: threading.Lock = field(default_factory=threading.Lock)


class PreviewSourceStore:
    """A small disk-backed source cache with per-workspace, expiring IDs.

    Handles and expiry state exist only in memory. A serving runtime supplies
    a process-owned transient run directory; isolated tests may use a private
    temporary root directly without acquiring the serving guard.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        idle_ttl_seconds: int = DEFAULT_IDLE_TTL_SECONDS,
        max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
        max_source_pixels: int = DEFAULT_MAX_SOURCE_PIXELS,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_sources: int = DEFAULT_MAX_SOURCE_COUNT,
        display_max_edge: int = DEFAULT_DISPLAY_MAX_EDGE,
        clock=time.time,
        owner: TransientInputOwner | None = None,
    ):
        limits = (idle_ttl_seconds, max_source_bytes, max_source_pixels, max_total_bytes, max_sources, display_max_edge)
        if any(limit <= 0 for limit in limits):
            raise ValueError("Preview source limits must be positive")
        self._owner = owner
        if owner is None:
            self.root = Path(os.path.abspath(Path(root).expanduser()))
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            configured_root = Path(os.path.abspath(Path(root).expanduser())).resolve(strict=False)
            owner_root = owner.configured_root.resolve(strict=False)
            if configured_root != owner_root:
                raise ValueError("Preview source root must match its transient input owner.")
            self.root = owner.run_root
        self.idle_ttl_seconds = idle_ttl_seconds
        self.max_source_bytes = max_source_bytes
        self.max_source_pixels = max_source_pixels
        self.max_total_bytes = max_total_bytes
        self.max_sources = max_sources
        self.display_max_edge = display_max_edge
        self._clock = clock
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._register_lock = threading.Lock()
        self._sources: dict[str, PreviewSource] = {}
        self._reserved_bytes = 0
        self._orphaned_allocations: set[Path] = set()
        self._closed = False
        self._owner_close_pending = False
        self._active_registrations = 0
        self._cleanup_callbacks: list[Callable[[str], None]] = []
        self._metrics = {
            "uploads": 0,
            "uploaded_bytes": 0,
            "display_decodes": 0,
            "display_derivatives": 0,
        }
        self._sweeper_stop: threading.Event | None = None
        self._sweeper_thread: threading.Thread | None = None

    def start_expiry_sweeper(self, interval_seconds: float | None = None) -> None:
        """Delete idle sources while the server is quiet."""
        if self._sweeper_thread and self._sweeper_thread.is_alive():
            return
        interval = interval_seconds or max(1.0, min(self.idle_ttl_seconds / 4, 60))
        self._sweeper_stop = threading.Event()

        def sweep_periodically():
            while not self._sweeper_stop.wait(interval):
                self.sweep_expired()

        self._sweeper_thread = threading.Thread(
            target=sweep_periodically,
            name="preview-source-expiry",
            daemon=True,
        )
        self._sweeper_thread.start()

    def stop_expiry_sweeper(self) -> None:
        stop_event = self._sweeper_stop
        thread = self._sweeper_thread
        if stop_event is not None:
            stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        self._sweeper_stop = None
        self._sweeper_thread = None

    def close(self, *, wait: bool = True) -> None:
        """Retire staged inputs and release the serving root after readers."""
        self.stop_expiry_sweeper()
        with self._condition:
            self._closed = True
            for source in list(self._sources.values()):
                source.release_requested = True
                if source.active_leases == 0:
                    self._delete_source(source)

            if wait:
                while self._active_registrations or any(
                    source.active_leases for source in self._sources.values()
                ):
                    self._condition.wait()
                for source in list(self._sources.values()):
                    self._delete_source(source)
                self._retry_orphaned_allocations()

            if self._owner is not None:
                has_active_work = self._active_registrations or any(
                    source.active_leases for source in self._sources.values()
                )
                if has_active_work:
                    self._owner_close_pending = True
                else:
                    self._owner.close()
                    self._owner_close_pending = False

    def sweep_expired(self) -> int:
        with self._lock:
            before = len(self._sources)
            self._expire_idle_sources()
            return before - len(self._sources)

    @staticmethod
    def workspace_hash(workspace_id: str) -> str:
        return hashlib.sha256(workspace_id.encode("utf-8")).hexdigest()

    @property
    def metrics(self) -> dict[str, int]:
        with self._lock:
            return dict(self._metrics)

    def add_cleanup_callback(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            self._cleanup_callbacks.append(callback)

    def register(self, stream: BinaryIO, filename: str, workspace_id: str) -> PreviewSource:
        """Stream one bounded image into private storage and inspect its header."""
        if not self._register_lock.acquire(blocking=False):
            raise PreviewSourceCapacity("Another image is being prepared. Try again shortly.")
        source_id = uuid4().hex
        directory: Path | None = None
        digest = hashlib.sha256()
        byte_size = 0
        reserved_size = 0
        committed = False
        registration_started = False
        try:
            with self._condition:
                if self._closed:
                    raise PreviewSourceCapacity("Preview storage is closed.")
                self._active_registrations += 1
                registration_started = True
                directory = self._allocate_directory()
                self._expire_idle_sources()
            original_path = directory / "original"
            with original_path.open("xb") as destination:
                while True:
                    chunk = stream.read(_UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    byte_size += len(chunk)
                    if byte_size > self.max_source_bytes:
                        raise PreviewSourceTooLarge(
                            f"Preview source images must be {self.max_source_bytes // (1024 * 1024)} MB or smaller."
                        )
                    with self._lock:
                        self._make_room(len(chunk))
                        self._reserved_bytes += len(chunk)
                        reserved_size += len(chunk)
                    destination.write(chunk)
                    digest.update(chunk)
            if byte_size == 0:
                raise PreviewSourceInvalid("The selected image is empty.")
            try:
                with original_path.open("rb") as image_stream:
                    inspection = inspect_image(
                        image_stream,
                        filename,
                        max_bytes=self.max_source_bytes,
                        max_pixels=self.max_source_pixels,
                    )
            except ImageIntakeTooLarge as exc:
                if exc.limit_kind == "pixels":
                    message = (
                        f"Preview source images must contain "
                        f"{effective_pixel_limit(self.max_source_pixels):,} pixels or fewer."
                    )
                else:
                    max_megabytes = max(1, self.max_source_bytes // (1024 * 1024))
                    message = f"Preview source images must be {max_megabytes} MB or smaller."
                raise PreviewSourceTooLarge(message) from exc
            except ImageIntakeInvalid as exc:
                raise PreviewSourceInvalid(str(exc)) from exc

            width, height = inspection.width, inspection.height
            image_format = inspection.image_format

            now = self._clock()
            safe_filename = inspection.safe_filename
            source = PreviewSource(
                source_id=source_id,
                owner_hash=self.workspace_hash(workspace_id),
                directory=directory,
                original_path=original_path,
                original_filename=safe_filename,
                byte_size=byte_size,
                sha256=digest.hexdigest(),
                width=width,
                height=height,
                image_format=image_format,
                created_at=now,
                last_accessed_at=now,
                expires_at=now + self.idle_ttl_seconds,
            )
            with self._condition:
                if self._closed:
                    raise PreviewSourceCapacity("Preview storage is closed.")
                self._reserved_bytes -= reserved_size
                reserved_size = 0
                self._sources[source_id] = source
                committed = True
                self._metrics["uploads"] += 1
                self._metrics["uploaded_bytes"] += byte_size
            logger.info(
                "Registered preview source id=%s bytes=%s dimensions=%sx%s format=%s",
                source_id, byte_size, width, height, image_format,
            )
            return source
        except Exception:
            if directory is not None and not committed:
                if not self._release_directory(directory):
                    with self._lock:
                        self._orphaned_allocations.add(directory)
            raise
        finally:
            if reserved_size:
                with self._condition:
                    self._reserved_bytes -= reserved_size
            if registration_started:
                with self._condition:
                    self._active_registrations -= 1
                    self._condition.notify_all()
                    self._close_owner_when_idle()
            self._register_lock.release()

    @contextmanager
    def lease(self, source_id: str, workspace_id: str) -> Iterator[PreviewSource]:
        """Pin a source while a preview or export reads its original."""
        if not _SOURCE_ID_PATTERN.fullmatch(source_id or ""):
            raise PreviewSourceNotFound("Preview source not found.")
        now = self._clock()
        with self._lock:
            source = self._sources.get(source_id)
            if (
                self._closed
                or source is None
                or source.release_requested
                or not hmac.compare_digest(source.owner_hash, self.workspace_hash(workspace_id))
            ):
                raise PreviewSourceNotFound("Preview source expired. Reopen the image to prepare it again.")
            if source.expires_at <= now:
                source.release_requested = True
                if source.active_leases == 0:
                    self._delete_source(source)
                raise PreviewSourceNotFound("Preview source expired. Reopen the image to prepare it again.")
            source.active_leases += 1
            self._touch(source, now)
        try:
            yield source
        finally:
            with self._condition:
                source.active_leases -= 1
                expired = source.expires_at <= self._clock()
                if expired:
                    source.release_requested = True
                if self._closed:
                    source.release_requested = True
                if source.release_requested and source.active_leases == 0:
                    self._delete_source(source)
                elif not source.release_requested:
                    self._touch(source, self._clock())
                self._condition.notify_all()
                self._close_owner_when_idle()

    def release(self, source_id: str, workspace_id: str) -> bool:
        """Release an unused source immediately, or after its active readers."""
        with self._lock:
            source = self._sources.get(source_id)
            if source is None or not hmac.compare_digest(source.owner_hash, self.workspace_hash(workspace_id)):
                return False
            if source.release_requested:
                return False
            if source.expires_at <= self._clock():
                source.release_requested = True
                if source.active_leases == 0:
                    self._delete_source(source)
                return False
            source.release_requested = True
            if source.active_leases == 0:
                self._delete_source(source)
            return True

    def create_display_image(self, source: PreviewSource) -> Path:
        """Create a cached, oriented PNG bounded by the display edge."""
        with source.display_lock:
            display_path = source.directory / "display.png"
            if display_path.is_file():
                source.display_path = display_path
                return display_path
            temporary_path = source.directory / "display.png.tmp"
            if source.pending_display_bytes or self._path_exists(temporary_path):
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError as exc:
                    raise PreviewSourceCapacity("A previous display image could not be reclaimed.") from exc
                with self._lock:
                    source.pending_display_bytes = 0
            writer = None
            try:
                effective_limit = effective_pixel_limit(self.max_source_pixels)
                if source.width * source.height > effective_limit:
                    raise PreviewSourceTooLarge(
                        f"Preview source images must contain {effective_limit:,} pixels or fewer."
                    )
                with Image.open(source.original_path) as image:
                    image.thumbnail((self.display_max_edge, self.display_max_edge))
                    image = ImageOps.exif_transpose(image)
                    has_alpha = "A" in image.getbands() or "transparency" in image.info
                    display = image.convert("RGBA" if has_alpha else "RGB")
                    with temporary_path.open("xb") as destination:
                        writer = _ReservedImageWriter(self, destination, source.source_id)
                        display.save(writer, format="PNG", optimize=False)
                        writer.flush()
                with self._lock:
                    # Promote the reserved bytes to committed source storage in
                    # one locked step so concurrent uploads see the full cost.
                    os.replace(temporary_path, display_path)
                    source.display_path = display_path
                    self._reserved_bytes -= writer.reserved_bytes
                    writer.reserved_bytes = 0
                    self._metrics["display_decodes"] += 1
                    self._metrics["display_derivatives"] += 1
                    now = self._clock()
                    if source.release_requested or source.expires_at <= now or self._closed:
                        source.release_requested = True
                    else:
                        self._touch(source, now)
            except Exception:
                temporary_remains = False
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    temporary_remains = self._path_exists(temporary_path)
                if writer is not None and writer.reserved_bytes:
                    with self._lock:
                        outstanding = writer.reserved_bytes
                        self._reserved_bytes -= outstanding
                        if temporary_remains:
                            source.pending_display_bytes += outstanding
                        writer.reserved_bytes = 0
                raise
            return display_path

    def _touch(self, source: PreviewSource, now: float) -> None:
        source.last_accessed_at = now
        source.expires_at = now + self.idle_ttl_seconds

    def _expire_idle_sources(self) -> None:
        now = self._clock()
        for source in list(self._sources.values()):
            if source.expires_at <= now:
                source.release_requested = True
            if source.release_requested and source.active_leases == 0:
                self._delete_source(source)
        self._retry_orphaned_allocations()

    def _make_room(
        self,
        incoming_bytes: int,
        excluded_source_ids: set[str] | None = None,
        *,
        enforce_source_count: bool = True,
    ) -> None:
        self._expire_idle_sources()
        excluded_source_ids = excluded_source_ids or set()
        candidates = sorted(
            (
                source for source in self._sources.values()
                if source.active_leases == 0 and source.source_id not in excluded_source_ids
            ),
            key=lambda source: source.last_accessed_at,
        )
        while self._over_capacity(incoming_bytes, enforce_source_count):
            if not candidates:
                raise PreviewSourceCapacity("Preview storage is busy. Try again shortly.")
            source = candidates.pop(0)
            self._delete_source(source)

    def _over_capacity(self, incoming_bytes: int, enforce_source_count: bool) -> bool:
        allocation_count = len(self._sources) + len(self._orphaned_allocations)
        total_bytes = self._reserved_bytes + sum(
            self._source_disk_bytes(source) for source in self._sources.values()
        ) + sum(self._directory_bytes(path) for path in self._orphaned_allocations)
        return (
            (enforce_source_count and allocation_count >= self.max_sources)
            or total_bytes + incoming_bytes > self.max_total_bytes
        )

    def _source_disk_bytes(self, source: PreviewSource) -> int:
        measured = safe_directory_size(
            source.directory,
            exclude_root_names=frozenset({"display.png.tmp"}),
        )
        if measured is None:
            return self.max_total_bytes
        return measured + source.pending_display_bytes

    def _delete_source(self, source: PreviewSource) -> bool:
        source.release_requested = True
        if source.active_leases:
            return False
        if not self._release_directory(source.directory):
            return False
        if self._sources.pop(source.source_id, None) is None:
            return True
        for callback in self._cleanup_callbacks:
            try:
                callback(source.source_id)
            except Exception:
                logger.exception("Preview source cleanup callback failed")
        return True

    def _allocate_directory(self) -> Path:
        if self._owner is not None:
            return self._owner.allocate()
        directory = self.root / f"input-{uuid4().hex}"
        directory.mkdir(mode=0o700)
        return directory

    def _release_directory(self, directory: Path) -> bool:
        if self._owner is not None:
            return self._owner.release(directory)
        try:
            info = directory.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if not directory.is_dir() or directory.is_symlink() or info.st_uid != os.geteuid():
            return False
        try:
            shutil.rmtree(directory)
        except OSError:
            return not self._path_exists(directory)
        return not self._path_exists(directory)

    def _retry_orphaned_allocations(self) -> None:
        for directory in list(self._orphaned_allocations):
            if self._release_directory(directory):
                self._orphaned_allocations.discard(directory)

    def _close_owner_when_idle(self) -> None:
        if self._owner is None or not self._owner_close_pending:
            return
        if self._active_registrations or any(source.active_leases for source in self._sources.values()):
            return
        self._owner.close()
        self._owner_close_pending = False

    @staticmethod
    def _path_exists(path: Path) -> bool:
        try:
            path.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def _directory_bytes(self, directory: Path) -> int:
        measured = safe_directory_size(directory)
        return self.max_total_bytes if measured is None else measured
