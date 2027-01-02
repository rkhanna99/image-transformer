"""Strict public job DTOs, separate from mutable persisted records."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from backend.schemas.common import NonEmptyText, PositiveInteger, RelativeUrl, StrictText


JobStatus = Literal["queued", "running", "succeeded", "failed"]
JobType = Literal["metadata", "border", "palette"]
OutputFilename = Annotated[
    str,
    StringConstraints(strict=True, min_length=1),
]
Frequency = Annotated[float, Field(strict=True, gt=0, le=1, allow_inf_nan=False)] | Annotated[
    int, Field(strict=True, gt=0, le=1)
]


def _is_safe_filename(value: str) -> bool:
    return (
        value not in {".", ".."}
        and not any(character in value for character in ("/", "\\"))
        and not any(ord(character) < 32 for character in value)
    )


class MetadataOptions(BaseModel):
    """Validated partial metadata options using the browser's wire aliases."""

    model_config = ConfigDict(extra="forbid", strict=True)

    overlayStyle: Literal["original", "card", "overlay", "film"] | None = None
    themeTone: Literal["linen-light", "slate-dark"] | None = None
    showGpsCoordinates: bool | None = None
    showColorStrip: bool | None = None


class JobOutput(BaseModel):
    """Public fields from one generated result; storage paths are never accepted."""

    model_config = ConfigDict(extra="forbid", strict=True)

    output_filename: OutputFilename
    input_filename: StrictText | None = None
    preview_filename: StrictText | None = None
    client_image_id: StrictText | None = None
    metadata_options: MetadataOptions | None = None
    photo_title: StrictText | None = None

    @field_validator("output_filename", "input_filename", "preview_filename")
    @classmethod
    def validate_public_filename(cls, value: str | None) -> str | None:
        if value is not None and not _is_safe_filename(value):
            raise ValueError("Invalid public filename")
        return value


class PaletteSwatch(BaseModel):
    """One public color sample."""

    model_config = ConfigDict(extra="forbid", strict=True)

    hex: Annotated[str, StringConstraints(strict=True, pattern=r"^#[0-9A-Fa-f]{6}$")]
    frequency: Frequency


class ProcessingJob(BaseModel):
    """Allowlisted shape consumed by the React saved-job and submit readers."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: NonEmptyText
    type: JobType
    source: NonEmptyText
    status: JobStatus
    total_items: PositiveInteger
    created_at: NonEmptyText
    updated_at: NonEmptyText
    outputs: list[JobOutput] = Field(default_factory=list)
    error: StrictText | None = None
    preview_urls: list[RelativeUrl]
    image_urls: list[RelativeUrl]
    download_filenames: list[OutputFilename]
    results_page_url: RelativeUrl
    status_url: RelativeUrl
    palette: list[PaletteSwatch] | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def validate_aligned_outputs(self) -> "ProcessingJob":
        output_count = len(self.outputs)
        if (
            len(self.preview_urls) != output_count
            or len(self.image_urls) != output_count
            or len(self.download_filenames) != output_count
            or self.download_filenames
            != [output.output_filename for output in self.outputs]
        ):
            raise ValueError("Job output URLs must align with output files")
        if self.status in {"queued", "running"} and output_count:
            raise ValueError("Unfinished jobs cannot expose output files")
        if self.status == "succeeded" and output_count != self.total_items:
            raise ValueError("Successful jobs must expose every output file")
        if self.status == "failed" and output_count > self.total_items:
            raise ValueError("Failed jobs cannot expose more outputs than requested")
        return self

    @field_validator("preview_urls", "image_urls")
    @classmethod
    def validate_asset_urls(cls, values: list[str]) -> list[str]:
        if any(not _is_relative_url(value) for value in values):
            raise ValueError("Invalid relative asset URL")
        return values

    @field_validator("results_page_url", "status_url")
    @classmethod
    def validate_page_urls(cls, value: str) -> str:
        if not _is_relative_url(value):
            raise ValueError("Invalid relative page URL")
        return value

    @field_validator("download_filenames")
    @classmethod
    def validate_download_filenames(cls, values: list[str]) -> list[str]:
        if any(not _is_safe_filename(value) for value in values):
            raise ValueError("Invalid download filename")
        return values


def _is_relative_url(value: str) -> bool:
    return (
        value.startswith("/")
        and not value.startswith("//")
        and "\\" not in value
        and not any(ord(character) < 32 for character in value)
    )
