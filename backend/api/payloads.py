"""Normalize ASGI form fields through the established domain validators."""

from __future__ import annotations

from typing import Any

from models.commands import (
    BorderJobPayload,
    MetadataBatchPayload,
    MetadataImagePayload,
    parse_batch_metadata_payload as _parse_batch_metadata_payload,
    parse_border_payload as _parse_border_payload,
    parse_single_metadata_payload as _parse_single_metadata_payload,
)


def parse_single_metadata_payload(form: Any) -> MetadataImagePayload:
    """Parse JSON-string or legacy single-image fields once via domain rules."""
    return _parse_single_metadata_payload(form)


def parse_batch_metadata_payload(form: Any, image_count: int) -> MetadataBatchPayload:
    """Normalize ordered legacy or JSON batch fields independently of files."""
    return _parse_batch_metadata_payload(form, image_count)


def parse_border_payload(form: Any, image_count: int | None = None) -> BorderJobPayload:
    """Parse border options while leaving multipart streams outside the DTO."""
    return _parse_border_payload(form, image_count)
