"""Temporary, workspace-scoped storage for live preview source images."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import BinaryIO, Callable, Iterator
from uuid import uuid4
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.utils import secure_filename

logger = logging.getLogger("image_transformer.previews.sources")

DEFAULT_IDLE_TTL_SECONDS = 30 * 60
DEFAULT_MAX_SOURCE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_SOURCE_PIXELS = 100_000_000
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
        try:
            written = self._destination.write(data)
        except Exception:
            self.release(size)
            raise
        if written != size:
            self.release(size - written)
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
    last_manifest_write: float = 0.0
    display_lock: threading.Lock = field(default_factory=threading.Lock)

    def as_manifest(self) -> dict:
        return {
            "source_id": self.source_id,
            "owner_hash": self.owner_hash,
            "original_filename": self.original_filename,
            "byte_size": self.byte_size,
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
            "image_format": self.image_format,
            "created_at": self.created_at,
            "last_accessed_at": self.last_accessed_at,
            "expires_at": self.expires_at,
        }


class PreviewSourceStore:
    """A small disk-backed source cache with per-workspace, expiring IDs.

    The in-memory index and admission limits apply to the current application
    process. The manifest lets one worker recover sources after an application
    restart. Production currently runs a single Gunicorn worker.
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
    ):
        limits = (idle_ttl_seconds, max_source_bytes, max_source_pixels, max_total_bytes, max_sources, display_max_edge)
        if any(limit <= 0 for limit in limits):
            raise ValueError("Preview source limits must be positive")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.idle_ttl_seconds = idle_ttl_seconds
        self.max_source_bytes = max_source_bytes
        self.max_source_pixels = max_source_pixels
        self.max_total_bytes = max_total_bytes
        self.max_sources = max_sources
        self.display_max_edge = display_max_edge
        self._clock = clock
        self._lock = threading.RLock()
        self._register_lock = threading.Lock()
        self._sources: dict[str, PreviewSource] = {}
        self._reserved_bytes = 0
        self._cleanup_callbacks: list[Callable[[str], None]] = []
        self._metrics = {
            "uploads": 0,
            "uploaded_bytes": 0,
            "display_decodes": 0,
            "display_derivatives": 0,
        }
        self._load_unexpired_sources()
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
        directory = self.root / source_id
        digest = hashlib.sha256()
        byte_size = 0
        reserved_size = 0
        try:
            with self._lock:
                self._expire_idle_sources()
            directory.mkdir(mode=0o700)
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
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                try:
                    with Image.open(original_path) as image:
                        width, height = self._oriented_size(image)
                        image_format = image.format or "UNKNOWN"
                        if width <= 0 or height <= 0 or width * height > self.max_source_pixels:
                            raise PreviewSourceTooLarge(
                                f"Preview source images must contain {self.max_source_pixels:,} pixels or fewer."
                            )
                        if image_format not in Image.OPEN:
                            raise PreviewSourceInvalid("The selected image format is not supported.")
                except PreviewSourceError:
                    raise
                except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
                    raise PreviewSourceTooLarge("The selected image is too large to preview.") from exc
                except (OSError, UnidentifiedImageError, ValueError) as exc:
                    raise PreviewSourceInvalid("Unable to read this image. Choose a valid, supported image file.") from exc

            now = self._clock()
            safe_filename = secure_filename(filename) or "image"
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
            with self._lock:
                self._reserved_bytes -= reserved_size
                reserved_size = 0
                self._write_manifest(source)
                self._sources[source_id] = source
                self._metrics["uploads"] += 1
                self._metrics["uploaded_bytes"] += byte_size
            logger.info(
                "Registered preview source id=%s bytes=%s dimensions=%sx%s format=%s",
                source_id, byte_size, width, height, image_format,
            )
            return source
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        finally:
            if reserved_size:
                with self._lock:
                    self._reserved_bytes -= reserved_size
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
                source is None
                or source.release_requested
                or source.expires_at <= now
                or not hmac.compare_digest(source.owner_hash, self.workspace_hash(workspace_id))
            ):
                if source is not None and source.expires_at <= now and source.active_leases == 0:
                    self._delete_source(source)
                raise PreviewSourceNotFound("Preview source expired. Reopen the image to prepare it again.")
            source.active_leases += 1
            self._touch(source, now)
        try:
            yield source
        finally:
            with self._lock:
                source.active_leases -= 1
                if source.release_requested and source.active_leases == 0:
                    self._delete_source(source)
                else:
                    self._touch(source, self._clock())

    def release(self, source_id: str, workspace_id: str) -> bool:
        """Release an unused source immediately, or after its active readers."""
        with self._lock:
            source = self._sources.get(source_id)
            if source is None or not hmac.compare_digest(source.owner_hash, self.workspace_hash(workspace_id)):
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
            writer = None
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", Image.DecompressionBombWarning)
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
                    self._touch(source, self._clock())
            except Exception:
                if writer is not None:
                    writer.release(writer.reserved_bytes)
                temporary_path.unlink(missing_ok=True)
                raise
            return display_path

    def _load_unexpired_sources(self) -> None:
        now = self._clock()
        with self._lock:
            for manifest_path in self.root.glob("*/manifest.json"):
                directory = manifest_path.parent
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    source_id = manifest["source_id"]
                    if not _SOURCE_ID_PATTERN.fullmatch(source_id) or directory.name != source_id:
                        raise ValueError("Unexpected preview source ID")
                    original_path = directory / "original"
                    source = PreviewSource(
                        source_id=source_id,
                        owner_hash=manifest["owner_hash"],
                        directory=directory,
                        original_path=original_path,
                        original_filename=manifest["original_filename"],
                        byte_size=int(manifest["byte_size"]),
                        sha256=manifest["sha256"],
                        width=int(manifest["width"]),
                        height=int(manifest["height"]),
                        image_format=manifest["image_format"],
                        created_at=float(manifest["created_at"]),
                        last_accessed_at=float(manifest["last_accessed_at"]),
                        expires_at=float(manifest["expires_at"]),
                        display_path=directory / "display.png" if (directory / "display.png").is_file() else None,
                        last_manifest_write=now,
                    )
                    if source.expires_at <= now or not source.original_path.is_file():
                        shutil.rmtree(directory, ignore_errors=True)
                        continue
                    self._sources[source_id] = source
                except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
                    logger.warning("Removing invalid temporary preview source directory %s", directory.name)
                    shutil.rmtree(directory, ignore_errors=True)
            for directory in self.root.iterdir():
                if directory.is_dir() and directory.name not in self._sources:
                    shutil.rmtree(directory, ignore_errors=True)

    @staticmethod
    def _oriented_size(image: Image.Image) -> tuple[int, int]:
        width, height = image.size
        try:
            orientation = image.getexif().get(274)
        except (AttributeError, OSError, ValueError):
            orientation = None
        if orientation in {5, 6, 7, 8}:
            return height, width
        return width, height

    def _touch(self, source: PreviewSource, now: float) -> None:
        source.last_accessed_at = now
        source.expires_at = now + self.idle_ttl_seconds
        if now - source.last_manifest_write >= 30:
            self._write_manifest(source)

    def _write_manifest(self, source: PreviewSource) -> None:
        manifest_path = source.directory / "manifest.json"
        temporary_path = source.directory / "manifest.json.tmp"
        temporary_path.write_text(json.dumps(source.as_manifest()), encoding="utf-8")
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, manifest_path)
        source.last_manifest_write = self._clock()

    def _expire_idle_sources(self) -> None:
        now = self._clock()
        for source in list(self._sources.values()):
            if source.expires_at <= now and source.active_leases == 0:
                self._delete_source(source)

    def _make_room(
        self,
        incoming_bytes: int,
        excluded_source_ids: set[str] | None = None,
        *,
        enforce_source_count: bool = True,
    ) -> None:
        self._expire_idle_sources()
        excluded_source_ids = excluded_source_ids or set()
        total_bytes = self._reserved_bytes + sum(
            self._source_disk_bytes(source) for source in self._sources.values()
        )
        candidates = sorted(
            (
                source for source in self._sources.values()
                if source.active_leases == 0 and source.source_id not in excluded_source_ids
            ),
            key=lambda source: source.last_accessed_at,
        )
        while (
            (enforce_source_count and len(self._sources) >= self.max_sources)
            or total_bytes + incoming_bytes > self.max_total_bytes
        ):
            if not candidates:
                raise PreviewSourceCapacity("Preview storage is busy. Try again shortly.")
            source = candidates.pop(0)
            total_bytes -= self._source_disk_bytes(source)
            self._delete_source(source)
        if incoming_bytes > self.max_total_bytes:
            raise PreviewSourceCapacity("Preview storage is at capacity.")

    @staticmethod
    def _source_disk_bytes(source: PreviewSource) -> int:
        total = 0
        for path in (source.original_path, source.display_path):
            if path and path.is_file():
                try:
                    total += path.stat().st_size
                except OSError:
                    pass
        return total

    def _delete_source(self, source: PreviewSource) -> None:
        self._sources.pop(source.source_id, None)
        shutil.rmtree(source.directory, ignore_errors=True)
        for callback in self._cleanup_callbacks:
            callback(source.source_id)
