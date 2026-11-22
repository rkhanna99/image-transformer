"""Typed descriptions of persisted jobs and their generated files."""

from typing import Any, NotRequired, TypedDict


class JobOutput(TypedDict):
    input_filename: str
    output_filename: str
    output_path: str
    preview_filename: NotRequired[str]
    preview_path: NotRequired[str]
    client_image_id: NotRequired[str | None]
    metadata_options: NotRequired[dict[str, Any]]
    photo_title: NotRequired[str]


class JobRecord(TypedDict):
    id: str
    type: str
    source: str
    status: str
    total_items: int
    created_at: str
    updated_at: str
    outputs: list[JobOutput]
    error: str | None
    palette: NotRequired[list[dict[str, Any]]]
