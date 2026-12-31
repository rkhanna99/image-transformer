"""Bounded image header inspection shared by direct and staged uploads."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import struct
from typing import BinaryIO

from PIL import Image, UnidentifiedImageError
from werkzeug.utils import secure_filename


MIB = 1024 * 1024
DEFAULT_MAX_IMAGE_BYTES = 100 * MIB
DEFAULT_MAX_IMAGE_PIXELS = min(
    100_000_000,
    Image.MAX_IMAGE_PIXELS if Image.MAX_IMAGE_PIXELS is not None else 100_000_000,
)
MAX_SAFE_BASENAME_LENGTH = 180
INVALID_IMAGE_MESSAGE = "Unable to read this image. Please upload a valid, supported image file."

# Only formats with a Pillow decoder and matching Pillow encoder are accepted.
# The allowlist deliberately covers ordinary photo, web and raster interchange
# formats; it avoids decoder-only inputs whose suffix would not select a writer.
FORMAT_SUFFIXES = {
    "AVIF": (".avif", frozenset({".avif"})),
    "JPEG": (".jpg", frozenset({".jpg", ".jpeg"})),
    "PNG": (".png", frozenset({".png"})),
    "WEBP": (".webp", frozenset({".webp"})),
    "TIFF": (".tif", frozenset({".tif", ".tiff"})),
    "BMP": (".bmp", frozenset({".bmp"})),
    "GIF": (".gif", frozenset({".gif"})),
}


class ImageIntakeError(Exception):
    """Base class for safe image intake failures."""


class ImageIntakeInvalid(ImageIntakeError):
    """The input is not a complete image with a supported encoder contract."""


class ImageIntakeTooLarge(ImageIntakeError):
    """The input exceeds its configured byte or decoded-pixel budget."""

    def __init__(self, limit_kind: str, message: str):
        super().__init__(message)
        self.limit_kind = limit_kind


def _invalid_image() -> ImageIntakeInvalid:
    return ImageIntakeInvalid(INVALID_IMAGE_MESSAGE)


@dataclass(frozen=True)
class ImageInspection:
    image_format: str
    width: int
    height: int
    byte_size: int
    suffix: str
    safe_filename: str


def safe_basename(filename: str | None) -> str:
    """Return a short display basename independent of any path in the upload."""
    candidate = secure_filename(str(filename or "")) or "image"
    basename = Path(candidate).name
    stem, suffix = os.path.splitext(basename)
    if len(basename) <= MAX_SAFE_BASENAME_LENGTH:
        return basename
    suffix = suffix[:MAX_SAFE_BASENAME_LENGTH - 1]
    stem_limit = max(1, MAX_SAFE_BASENAME_LENGTH - len(suffix))
    return f"{stem[:stem_limit]}{suffix}"


def _format_suffix(image_format: str, filename: str) -> str:
    canonical, accepted = FORMAT_SUFFIXES[image_format]
    user_suffix = Path(filename).suffix.lower()
    return user_suffix if user_suffix in accepted else canonical


def suffix_for_format(image_format: str, filename: str | None) -> str:
    """Select a matching suffix from the decoded format, never from a mismatch."""
    safe_filename = safe_basename(filename)
    try:
        return _format_suffix(image_format, safe_filename)
    except KeyError as exc:
        raise ImageIntakeInvalid("The selected image format is not supported.") from exc


def _oriented_size(image: Image.Image) -> tuple[int, int]:
    width, height = image.size
    orientation = image.getexif().get(274)
    # Pillow's TIFF plugin already reports EXIF-oriented dimensions. JPEG and
    # the other accepted plugins expose raw dimensions until transpose.
    if image.format != "TIFF" and orientation in {5, 6, 7, 8}:
        return height, width
    return width, height


def _tiff_data_ranges(image: Image.Image) -> tuple[tuple[int, int], ...]:
    tags = image.tag_v2
    offsets = tags.get(324, tags.get(273))
    byte_counts = tags.get(325, tags.get(279))
    if isinstance(offsets, int):
        offsets = (offsets,)
    if isinstance(byte_counts, int):
        byte_counts = (byte_counts,)
    if not isinstance(offsets, (tuple, list)) or not isinstance(byte_counts, (tuple, list)):
        return ()
    if len(offsets) == 0 or len(offsets) != len(byte_counts):
        return ()
    try:
        return tuple((int(offset), int(size)) for offset, size in zip(offsets, byte_counts))
    except (TypeError, ValueError):
        return ()


def _verify_format_extent(
    stream: BinaryIO,
    image_format: str,
    byte_size: int,
    *,
    jpeg_scan_start: int = 0,
    tiff_ranges=(),
) -> None:
    if image_format == "JPEG":
        stream.seek(jpeg_scan_start)
        previous = b""
        found_end = False
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            if b"\xff\xd9" in previous + chunk:
                found_end = True
                break
            previous = chunk[-1:]
        if not found_end:
            raise _invalid_image()
    elif image_format == "TIFF":
        if not tiff_ranges or any(
            offset < 0 or size <= 0 or offset + size > byte_size
            for offset, size in tiff_ranges
        ):
            raise _invalid_image()
    elif image_format == "BMP":
        stream.seek(0)
        header = stream.read(14)
        if len(header) != 14 or header[:2] != b"BM":
            raise _invalid_image()
        declared_size, = struct.unpack_from("<I", header, 2)
        pixels_offset, = struct.unpack_from("<I", header, 10)
        if declared_size < 14 or declared_size > byte_size or pixels_offset > declared_size:
            raise _invalid_image()
    elif image_format == "GIF":
        stream.seek(max(0, byte_size - 1))
        if stream.read(1) != b";":
            raise _invalid_image()
    elif image_format == "WEBP":
        stream.seek(0)
        header = stream.read(12)
        if (
            len(header) != 12
            or header[:4] != b"RIFF"
            or header[8:12] != b"WEBP"
            or int.from_bytes(header[4:8], "little") + 8 > byte_size
        ):
            raise _invalid_image()
    elif image_format == "AVIF":
        stream.seek(0)
        offset = 0
        saw_file_type = False
        while offset < byte_size:
            stream.seek(offset)
            header = stream.read(8)
            if len(header) != 8:
                raise _invalid_image()
            box_size, box_type = struct.unpack(">I4s", header)
            header_size = 8
            if box_size == 1:
                extended = stream.read(8)
                if len(extended) != 8:
                    raise _invalid_image()
                box_size, = struct.unpack(">Q", extended)
                header_size = 16
            elif box_size == 0:
                box_size = byte_size - offset
            if box_size < header_size or offset + box_size > byte_size:
                raise _invalid_image()
            saw_file_type = saw_file_type or box_type == b"ftyp"
            offset += box_size
        if offset != byte_size or not saw_file_type:
            raise _invalid_image()


def _byte_limit_message(max_bytes: int) -> str:
    if max_bytes % MIB == 0:
        return f"Image files must be {max_bytes // MIB} MiB or smaller."
    return f"Image files must be {max_bytes:,} bytes or smaller."


def _pixel_limit_message(max_pixels: int) -> str:
    return f"Images must contain {max_pixels:,} pixels or fewer."


def effective_pixel_limit(max_pixels: int) -> int:
    pillow_limit = Image.MAX_IMAGE_PIXELS
    return min(max_pixels, pillow_limit if pillow_limit is not None else max_pixels)


def inspect_image(
    stream: BinaryIO,
    filename: str | None,
    *,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
    max_pixels: int = DEFAULT_MAX_IMAGE_PIXELS,
) -> ImageInspection:
    """Inspect a seekable upload without decoding its full raster.

    Pillow's ``verify`` checks the container after dimensions and EXIF
    orientation are known. It does not retain decoded pixels, so the renderer
    remains the only full raster decode on the job path.
    """
    if max_bytes <= 0 or max_pixels <= 0:
        raise ValueError("Image intake limits must be positive")

    try:
        stream.seek(0, os.SEEK_END)
        byte_size = stream.tell()
        stream.seek(0)
    except (AttributeError, OSError, ValueError) as exc:
        try:
            stream.seek(0)
        except Exception:
            pass
        raise ImageIntakeInvalid("Unable to read this image. Please upload a valid, supported image file.") from exc

    safe_filename = safe_basename(filename)
    effective_max_pixels = effective_pixel_limit(max_pixels)
    try:
        if byte_size <= 0:
            raise ImageIntakeInvalid("The selected image is empty.")
        if byte_size > max_bytes:
            raise ImageIntakeTooLarge("bytes", _byte_limit_message(max_bytes))

        Image.init()
        supported = tuple(
            image_format
            for image_format in FORMAT_SUFFIXES
            if image_format in Image.OPEN and image_format in Image.SAVE
        )
        tiff_ranges = ()
        jpeg_scan_start = 0
        with Image.open(stream, formats=supported) as image:
            image_format = image.format
            raw_width, raw_height = image.size
            if image_format not in FORMAT_SUFFIXES or image_format not in Image.SAVE:
                raise ImageIntakeInvalid("The selected image format is not supported.")
            if raw_width <= 0 or raw_height <= 0:
                raise _invalid_image()
            if raw_width * raw_height > effective_max_pixels:
                raise ImageIntakeTooLarge(
                    "pixels",
                    _pixel_limit_message(effective_max_pixels),
                )
            if image_format == "TIFF":
                tiff_ranges = _tiff_data_ranges(image)
            if image_format == "JPEG":
                jpeg_scan_start = stream.tell()
            image.verify()
        _verify_format_extent(
            stream,
            image_format,
            byte_size,
            jpeg_scan_start=jpeg_scan_start,
            tiff_ranges=tiff_ranges,
        )

        # Reopen only the header to inspect EXIF. Keeping this after verify
        # avoids getexif() moving plugin streams before their integrity check.
        stream.seek(0)
        with Image.open(stream, formats=(image_format,)) as image:
            width, height = _oriented_size(image)
        if width <= 0 or height <= 0:
            raise _invalid_image()
        suffix = _format_suffix(image_format, safe_filename)
        return ImageInspection(
            image_format=image_format,
            width=width,
            height=height,
            byte_size=byte_size,
            suffix=suffix,
            safe_filename=safe_filename,
        )
    except ImageIntakeError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageIntakeTooLarge("pixels", _pixel_limit_message(effective_max_pixels)) from exc
    except (OSError, UnidentifiedImageError, ValueError, SyntaxError) as exc:
        raise _invalid_image() from exc
    finally:
        try:
            stream.seek(0)
        except Exception:
            pass
