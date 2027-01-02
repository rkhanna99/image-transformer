"""Translate application data into HTTP response payloads."""

import math
import re

from flask import url_for

from services.job_errors import job_error_message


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


def _public_filename(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    filename = value.replace("\\", "/").rsplit("/", 1)[-1]
    if filename in {"", ".", ".."} or "\x00" in filename:
        return None
    return filename


def _public_metadata_options(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    projected = {}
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


def _public_output(output: object) -> dict | None:
    if not isinstance(output, dict):
        return None
    filename = _public_filename(output.get("output_filename"))
    if filename is None:
        return None

    public = {"output_filename": filename}
    input_filename = _public_filename(output.get("input_filename"))
    if input_filename is not None:
        public["input_filename"] = input_filename
    if "preview_filename" in output:
        preview_filename = _public_filename(output.get("preview_filename"))
        if preview_filename is not None:
            public["preview_filename"] = preview_filename

    client_image_id = output.get("client_image_id")
    if client_image_id is None or isinstance(client_image_id, str):
        if "client_image_id" in output:
            public["client_image_id"] = client_image_id

    metadata_options = _public_metadata_options(output.get("metadata_options"))
    if metadata_options is not None:
        public["metadata_options"] = metadata_options
    photo_title = output.get("photo_title")
    if isinstance(photo_title, str):
        public["photo_title"] = photo_title
    return public


def _public_palette(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    result = []
    for color in value:
        if not isinstance(color, dict):
            continue
        hex_value = color.get("hex")
        frequency = color.get("frequency")
        try:
            finite_frequency = math.isfinite(frequency)
        except (OverflowError, TypeError):
            finite_frequency = False
        if (
            not isinstance(hex_value, str)
            or re.fullmatch(r"#[0-9A-Fa-f]{6}", hex_value) is None
            or isinstance(frequency, bool)
            or not isinstance(frequency, (int, float))
            or not finite_frequency
        ):
            continue
        result.append({"hex": hex_value, "frequency": frequency})
    return result


def build_job_file_urls(
    job_id: str,
    outputs: list[dict],
    *,
    job: dict | None = None,
    job_results=None,
) -> tuple[list[str], list[str], list[str]]:
    preview_urls = []
    image_urls = []
    filenames = []
    source_outputs = job.get("outputs", []) if job is not None else []
    for index, output in enumerate(outputs):
        filename = output["output_filename"]
        preview_filename = output.get("preview_filename", filename)
        if (
            job_results is not None
            and job is not None
            and job.get("status") == "succeeded"
            and isinstance(source_outputs, list)
            and index < len(source_outputs)
        ):
            preview_filename, _preview_path = job_results.resolve_preview(job, source_outputs[index])
        preview_urls.append(url_for("pages.job_asset", job_id=job_id, filename=preview_filename))
        image_urls.append(url_for("pages.job_asset", job_id=job_id, filename=filename))
        filenames.append(filename)
    return preview_urls, image_urls, filenames


def serialize_job(job: dict, job_results=None) -> dict:
    payload = {field: job[field] for field in _PUBLIC_JOB_FIELDS if field in job}
    if "error" in job:
        payload["error"] = job_error_message(job["error"])

    outputs = [
        projected
        for output in job.get("outputs", [])
        if (projected := _public_output(output)) is not None
    ]
    if "outputs" in job:
        payload["outputs"] = outputs
    preview_urls, image_urls, filenames = build_job_file_urls(
        job["id"],
        outputs,
        job=job,
        job_results=job_results,
    )
    payload["preview_urls"] = preview_urls
    payload["image_urls"] = image_urls
    payload["download_filenames"] = filenames
    payload["results_page_url"] = url_for("pages.results_page", job_id=job["id"])
    payload["status_url"] = url_for("jobs.job_status", job_id=job["id"])
    if "palette" in job:
        payload["palette"] = _public_palette(job["palette"])
    return payload
