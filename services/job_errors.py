"""Stable public messages for processing failures and historical job records."""

from __future__ import annotations

from PIL import Image, UnidentifiedImageError
from processing_scripts.canvas_limits import CANVAS_LIMIT_ERROR


SAFE_JOB_ERROR = "Unable to process this job. Check the image and settings, then try again."
SAFE_IMAGE_ERROR = "Unable to read this image. Please upload a valid, supported image file."
SAFE_LOCATION_ERROR = "Could not look up this address. Check your connection and try again."

_SAFE_JOB_MESSAGES = frozenset({
    "A location must be provided if latitude/longitude are not provided",
    "Could not look up this address. Check your connection and try again.",
    "Could not find this address. Try a more specific location.",
    "Invalid custom aspect ratio",
    "Invalid aspect ratio",
    "Aspect ratio dimensions must be positive",
    "The image has no visible pixels.",
    "The selected image is empty.",
    "The selected image format is not supported.",
    "Unable to read this image. Please upload a valid, supported image file.",
    "Unable to read this image. Choose a valid, supported image file.",
    "Job interrupted by application restart",
    CANVAS_LIMIT_ERROR,
})

_SAFE_LOCATION_MESSAGES = frozenset({
    "Enter an address or a complete latitude and longitude pair.",
    "Could not look up this address. Check your connection and try again.",
    "Could not find this address. Try a more specific location.",
    "The address returned an invalid latitude.",
    "The address returned an invalid longitude.",
    "Place was not found.",
})


def _message(value: str | BaseException | None) -> str | None:
    if value is None:
        return None
    return str(value)


def job_error_message(error: str | BaseException | None) -> str | None:
    """Return a safe, stable status message without exposing exception details."""
    if error is None:
        return None
    if error == "":
        return ""
    if isinstance(error, (UnidentifiedImageError, Image.DecompressionBombError)):
        return SAFE_IMAGE_ERROR

    message = _message(error)
    if message in _SAFE_JOB_MESSAGES:
        return message
    return SAFE_JOB_ERROR


def location_error_message(error: str | BaseException) -> str:
    """Keep known lookup guidance and replace provider supplied text."""
    message = _message(error)
    if message in _SAFE_LOCATION_MESSAGES:
        return message
    return SAFE_LOCATION_ERROR
