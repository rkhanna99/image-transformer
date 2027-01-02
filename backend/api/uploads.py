"""Bounded multipart parsing and framework-neutral upload ownership."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from typing import BinaryIO, Iterable

from starlette.exceptions import HTTPException
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import (
    FormParserError,
    FormParser,
    MultiPartException,
    MultiPartParser,
    parse_options_header,
)

from backend.api.limits import (
    DEFAULT_MAX_FORM_FIELDS,
    DEFAULT_MAX_FORM_FILES,
    DEFAULT_MAX_FORM_PARTS,
    DEFAULT_MAX_FORM_PART_BYTES,
)
from services.image_intake import DEFAULT_MAX_IMAGE_BYTES


COPY_CHUNK_BYTES = 64 * 1024
MALFORMED_MULTIPART_MESSAGE = "Invalid multipart form data."


@dataclass(frozen=True)
class UploadFormLimits:
    """Finite Starlette multipart field, file and text-part limits."""

    max_parts: int = DEFAULT_MAX_FORM_PARTS
    max_files: int = DEFAULT_MAX_FORM_FILES
    max_fields: int = DEFAULT_MAX_FORM_FIELDS
    max_part_size: int = DEFAULT_MAX_FORM_PART_BYTES

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in (
            self.max_parts,
            self.max_files,
            self.max_fields,
            self.max_part_size,
        )):
            raise ValueError("Multipart limits must be non-negative integers")


DEFAULT_UPLOAD_FORM_LIMITS = UploadFormLimits()


class UploadTooLarge(ValueError):
    """Raised when a compatibility save exceeds its bounded copy budget."""


class UploadFormTooLarge(Exception):
    """Raised when a multipart count or text part crosses its configured cap."""


FORM_TOO_LARGE_MESSAGE = "The uploaded request is too large. Reduce its size and try again."


class UploadAdapter:
    """Small seekable upload surface independent of Starlette's request object."""

    def __init__(self, filename: str, stream: BinaryIO):
        if not callable(getattr(stream, "read", None)) or not callable(getattr(stream, "seek", None)):
            raise TypeError("An upload stream must support reading and seeking")
        self.filename = filename
        self.stream = stream
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed or bool(getattr(self.stream, "closed", False))

    def __bool__(self) -> bool:
        return bool(self.filename) and not self.closed

    def read(self, size: int = -1) -> bytes:
        self._ensure_open()
        return self.stream.read(size)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        self._ensure_open()
        return self.stream.seek(offset, whence)

    def tell(self) -> int:
        self._ensure_open()
        return self.stream.tell()

    def save(
        self,
        destination,
        buffer_size: int = COPY_CHUNK_BYTES,
        *,
        max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
    ) -> None:
        """Copy in bounded chunks, retaining the upload stream at position zero."""
        self._ensure_open()
        if type(buffer_size) is not int or buffer_size < 1:
            raise ValueError("buffer_size must be a positive integer")
        if type(max_bytes) is not int or max_bytes < 0:
            raise ValueError("max_bytes must be a non-negative integer")

        path_destination = isinstance(destination, (str, bytes, os.PathLike))
        target_path = Path(os.fsdecode(destination)) if path_destination else None
        temporary_path = None
        try:
            self.stream.seek(0)
            if target_path is not None:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix=f".{target_path.name}.",
                    suffix=".tmp",
                    dir=target_path.parent,
                    delete=False,
                ) as target:
                    temporary_path = Path(target.name)
                    self._copy_to(target, buffer_size, max_bytes)
                os.replace(temporary_path, target_path)
                temporary_path = None
            else:
                if not callable(getattr(destination, "write", None)):
                    raise TypeError("destination must be a path or writable stream")
                self._copy_to(destination, buffer_size, max_bytes)
        finally:
            try:
                self.stream.seek(0)
            finally:
                if temporary_path is not None:
                    try:
                        temporary_path.unlink()
                    except FileNotFoundError:
                        pass

    def _copy_to(self, target, buffer_size: int, max_bytes: int) -> None:
        total = 0
        while True:
            remaining = max_bytes - total
            chunk = self.stream.read(min(buffer_size, remaining + 1))
            if not chunk:
                break
            if len(chunk) > remaining:
                raise UploadTooLarge("Uploaded file exceeds its copy limit")
            view = memoryview(chunk)
            written_total = 0
            while written_total < len(view):
                written = target.write(view[written_total:])
                if type(written) is not int or written < 1:
                    raise OSError("Upload destination did not accept the complete chunk")
                written_total += written
            total += len(chunk)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stream.close()

    def _ensure_open(self) -> None:
        if self.closed:
            raise ValueError("The upload stream is closed")

    def __enter__(self) -> UploadAdapter:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


class _CompleteMultiPartParser(MultiPartParser):
    """Starlette multipart parser with an observable closing-boundary callback."""

    def __init__(self, *args, max_parts: int, **kwargs):
        self.completed = False
        self.max_parts = max_parts
        self.part_count = 0
        super().__init__(*args, **kwargs)

    def on_part_begin(self) -> None:
        self.part_count += 1
        if self.part_count > self.max_parts:
            raise UploadFormTooLarge()
        super().on_part_begin()

    def on_headers_finished(self) -> None:
        _, options = parse_options_header(self._current_part.content_disposition)
        if b"name" not in options:
            super().on_headers_finished()
            return
        if b"filename" in options:
            if self._current_files >= self.max_files:
                raise UploadFormTooLarge()
        elif self._current_fields >= self.max_fields:
            raise UploadFormTooLarge()
        super().on_headers_finished()

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if (
            self._current_part.file is None
            and len(self._current_part.data) + end - start > self.max_part_size
        ):
            raise UploadFormTooLarge()
        super().on_part_data(data, start, end)

    def on_end(self) -> None:
        self.completed = True


class ParsedUploadForm:
    """Parsed form fields with explicitly owned file streams."""

    def __init__(self, fields: FormData):
        safe_items = []
        self._adapters: list[tuple[str, UploadAdapter]] = []
        self._transferred: set[int] = set()
        self._closed = False
        for name, value in fields.multi_items():
            if isinstance(value, UploadFile):
                if value.file is None:
                    raise ValueError("The multipart upload stream is unavailable")
                self._adapters.append((name, UploadAdapter(str(value.filename or ""), value.file)))
            else:
                safe_items.append((name, value))
        self.fields = FormData(safe_items)

    def get(self, key, default=None):
        return self.fields.get(key, default)

    def getlist(self, key):
        return self.fields.getlist(key)

    def keys(self):
        return self.fields.keys()

    def __contains__(self, key) -> bool:
        return key in self.fields

    def uploads(self, field_name: str | None = None) -> tuple[UploadAdapter, ...]:
        selected = []
        for name, adapter in self._adapters:
            if field_name is not None and name != field_name:
                continue
            if id(adapter) in self._transferred:
                raise ValueError("The multipart upload has already been transferred")
            selected.append(adapter)
        return tuple(selected)

    def transfer(self, uploads: Iterable[UploadAdapter]) -> tuple[UploadAdapter, ...]:
        """Give selected private spools to a queue or other longer-lived owner."""
        selected = tuple(uploads)
        if len({id(upload) for upload in selected}) != len(selected):
            raise ValueError("An upload cannot be transferred twice")
        owned = {id(upload) for _, upload in self._adapters}
        if any(id(upload) not in owned or id(upload) in self._transferred for upload in selected):
            raise ValueError("Only uploads from this form can be transferred")
        self._transferred.update(id(upload) for upload in selected)
        return selected

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        first_error = None
        for _, adapter in self._adapters:
            if id(adapter) in self._transferred:
                continue
            try:
                adapter.close()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        self._adapters.clear()
        if first_error is not None:
            raise first_error


@asynccontextmanager
async def parse_upload_form(
    request,
    *,
    limits: UploadFormLimits = DEFAULT_UPLOAD_FORM_LIMITS,
):
    """Parse one form and own adapted files until use or explicit transfer.

    The adapter takes the parser's existing seekable spool directly. It does
    not copy the upload into a second request-sized buffer or temporary file.
    """
    if (
        getattr(request, "_body", None) is not None
        or getattr(request, "_stream_consumed", False)
        or getattr(request, "_form", None) is not None
    ):
        raise RuntimeError("Parse the request form exactly once before reading its body")

    content_type = request.headers.get("content-type", "")
    media_type, _ = parse_options_header(content_type)
    if media_type == b"multipart/form-data":
        parser = _CompleteMultiPartParser(
            request.headers,
            request.stream(),
            max_parts=limits.max_parts,
            max_files=limits.max_files,
            max_fields=limits.max_fields,
            max_part_size=limits.max_part_size,
        )
        try:
            fields = await parser.parse()
        except UploadFormTooLarge as exc:
            raise HTTPException(status_code=413, detail=FORM_TOO_LARGE_MESSAGE) from exc
        except MultiPartException as exc:
            raise HTTPException(status_code=400, detail=MALFORMED_MULTIPART_MESSAGE) from exc
        if not parser.completed:
            _close_partial_files(parser)
            raise HTTPException(status_code=400, detail=MALFORMED_MULTIPART_MESSAGE)
    elif media_type == b"application/x-www-form-urlencoded":
        parser = FormParser(
            request.headers,
            request.stream(),
            max_fields=min(limits.max_fields, limits.max_parts),
            max_part_size=limits.max_part_size,
        )
        try:
            fields = await parser.parse()
        except MultiPartException as exc:
            raise HTTPException(status_code=413, detail=FORM_TOO_LARGE_MESSAGE) from exc
        except FormParserError as exc:
            raise HTTPException(status_code=400, detail="Invalid form data.") from exc
    else:
        fields = FormData()

    parsed = ParsedUploadForm(fields)
    try:
        yield parsed
    finally:
        parsed.close()


def _close_partial_files(parser: _CompleteMultiPartParser) -> None:
    """Close every parser spool when finalize accepts a missing boundary."""
    first_error = None
    for stream in parser._files_to_close_on_error:
        try:
            stream.close()
        except Exception as exc:
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error
