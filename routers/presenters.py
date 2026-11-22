"""Translate application data into HTTP response payloads."""

from flask import url_for


def build_job_file_urls(job_id: str, outputs: list[dict]) -> tuple[list[str], list[str], list[str]]:
    preview_urls = []
    image_urls = []
    filenames = []
    for output in outputs:
        filename = output["output_filename"]
        preview_filename = output.get("preview_filename", filename)
        preview_urls.append(url_for("pages.job_asset", job_id=job_id, filename=preview_filename))
        image_urls.append(url_for("pages.job_asset", job_id=job_id, filename=filename))
        filenames.append(filename)
    return preview_urls, image_urls, filenames


def serialize_job(job: dict) -> dict:
    payload = dict(job)
    outputs = payload.get("outputs", [])
    preview_urls, image_urls, filenames = build_job_file_urls(job["id"], outputs)
    payload["preview_urls"] = preview_urls
    payload["image_urls"] = image_urls
    payload["download_filenames"] = filenames
    payload["results_page_url"] = url_for("pages.results_page", job_id=job["id"])
    payload["status_url"] = url_for("jobs.job_status", job_id=job["id"])
    return payload
