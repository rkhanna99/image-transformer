"""Project persisted job records into safe, relative HTTP response values."""

from collections.abc import Callable, Mapping
import math
from pathlib import Path
import re
from urllib.parse import quote

from backend.schemas.jobs import ProcessingJob
from services.job_errors import job_error_message


PreviewResolver = Callable[[Mapping[str, object], Mapping[str, object]], tuple[str, Path]]

_PUBLIC_JOB_FIELDS = (
    "id",
    "type",
    "source",
    "status",
    "total_items",
    "created_at",
    "updated_at",
)
_METADATA_STYLES = {"original", "card", "overlay", "film"}
_METADATA_TONES = {"linen-light", "slate-dark"}
_PALETTE_HEX = re.compile(r"#[0-9A-Fa-f]{6}\Z")


def _public_filename(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    filename = value.replace("\\", "/").rsplit("/", 1)[-1]
    if (
        filename in {"", ".", ".."}
        or "\x00" in filename
        or any(ord(character) < 32 for character in filename)
    ):
        return None
    return filename


def _canonical_filename(value: object) -> str | None:
    """Accept a filename exactly as declared, without path normalization."""

    if not isinstance(value, str):
        return None
    if (
        value in {"", ".", ".."}
        or "/" in value
        or "\\" in value
        or any(ord(character) < 32 for character in value)
    ):
        return None
    return value


def _public_metadata_options(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    projected: dict[str, object] = {}
    style = value.get("overlayStyle")
    if isinstance(style, str) and style in _METADATA_STYLES:
        projected["overlayStyle"] = style
    tone = value.get("themeTone")
    if isinstance(tone, str) and tone in _METADATA_TONES:
        projected["themeTone"] = tone
    for key in ("showGpsCoordinates", "showColorStrip"):
        if type(value.get(key)) is bool:
            projected[key] = value[key]
    return projected or None


def _public_output(output: object) -> dict[str, object] | None:
    if not isinstance(output, Mapping):
        return None
    filename = _public_filename(output.get("output_filename"))
    if filename is None:
        return None

    public: dict[str, object] = {"output_filename": filename}
    input_filename = _public_filename(output.get("input_filename"))
    if input_filename is not None:
        public["input_filename"] = input_filename

    # Historical Flask responses expose a safe basename here. This public
    # metadata never drives lookup; the checked resolver receives the original
    # output record and selects the URL filename independently.
    preview_filename = _public_filename(output.get("preview_filename"))
    if preview_filename is not None:
        public["preview_filename"] = preview_filename

    if "client_image_id" in output:
        client_image_id = output.get("client_image_id")
        if client_image_id is None or isinstance(client_image_id, str):
            public["client_image_id"] = client_image_id

    metadata_options = _public_metadata_options(output.get("metadata_options"))
    if metadata_options is not None:
        public["metadata_options"] = metadata_options
    photo_title = output.get("photo_title")
    if isinstance(photo_title, str):
        public["photo_title"] = photo_title
    return public


def _public_palette(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    result: list[dict[str, object]] = []
    for color in value:
        if not isinstance(color, Mapping):
            continue
        hex_value = color.get("hex")
        frequency = color.get("frequency")
        try:
            finite_frequency = math.isfinite(frequency)
        except (OverflowError, TypeError):
            finite_frequency = False
        if (
            not isinstance(hex_value, str)
            or _PALETTE_HEX.fullmatch(hex_value) is None
            or isinstance(frequency, bool)
            or not isinstance(frequency, (int, float))
            or not finite_frequency
            or not 0 < frequency <= 1
        ):
            continue
        result.append({"hex": hex_value, "frequency": frequency})
    return result


def _asset_url(job_id: str, filename: str) -> str:
    return (
        f"/static/uploads/jobs/{quote(job_id, safe='')}/"
        f"{quote(filename, safe='')}"
    )


def present_job(job: Mapping[str, object], resolve_preview: PreviewResolver) -> dict[str, object]:
    """Return the strict public projection without modifying its source record."""

    payload: dict[str, object] = {
        field: job[field] for field in _PUBLIC_JOB_FIELDS if field in job
    }
    if "error" in job:
        payload["error"] = job_error_message(job.get("error"))

    job_id = payload.get("id")
    if not isinstance(job_id, str):
        # The strict DTO reports an internal response defect without echoing data.
        job_id = ""

    preview_urls: list[str] = []
    image_urls: list[str] = []
    download_filenames: list[str] = []
    outputs: list[dict[str, object]] = []
    raw_outputs = job.get("outputs", [])
    successful = job.get("status") == "succeeded"
    if not isinstance(raw_outputs, list):
        raise ValueError("Invalid job output list")
    else:
        for original in raw_outputs:
            projected = _public_output(original)
            if projected is None:
                continue
            output_filename = projected["output_filename"]
            if not isinstance(output_filename, str):
                continue
            preview_filename = projected.get("preview_filename", output_filename)
            if successful:
                if not isinstance(original, Mapping):
                    raise ValueError("Invalid output record")
                resolved = resolve_preview(job, original)
                if (
                    not isinstance(resolved, tuple)
                    or len(resolved) != 2
                    or not isinstance(resolved[0], str)
                    or not isinstance(resolved[1], Path)
                ):
                    raise ValueError("Invalid checked preview result")
                checked_filename, _checked_path = resolved
                canonical_preview = _canonical_filename(checked_filename)
                if canonical_preview is None:
                    raise ValueError("Invalid checked preview filename")
                preview_filename = canonical_preview
            if not isinstance(preview_filename, str):
                preview_filename = output_filename
            outputs.append(projected)
            preview_urls.append(_asset_url(job_id, preview_filename))
            image_urls.append(_asset_url(job_id, output_filename))
            download_filenames.append(output_filename)

    if "outputs" in job:
        payload["outputs"] = outputs

    payload["preview_urls"] = preview_urls
    payload["image_urls"] = image_urls
    payload["download_filenames"] = download_filenames
    payload["results_page_url"] = f"/results/{quote(job_id, safe='')}"
    payload["status_url"] = f"/api/jobs/{quote(job_id, safe='')}"
    if "palette" in job:
        payload["palette"] = _public_palette(job.get("palette"))

    model = ProcessingJob.model_validate(payload)
    return model.model_dump(mode="json", exclude_unset=True)
