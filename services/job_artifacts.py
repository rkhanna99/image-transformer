"""Filesystem operations for inputs and generated job artifacts."""

import os
from pathlib import Path
import shutil

from services.image_intake import ImageInspection, safe_basename, suffix_for_format
from werkzeug.utils import secure_filename


def create_job_folder(upload_root: Path, job_id: str) -> Path:
    job_folder = upload_root / job_id
    job_folder.mkdir(parents=True, exist_ok=True)
    return job_folder


def save_uploaded_files(
    files,
    job_folder: Path,
    client_ids: list[str] | None = None,
    *,
    inspections: list[ImageInspection],
) -> list[dict]:
    if len(inspections) != len(files):
        raise ValueError("Image inspections must match the uploaded file list")
    saved_items = []
    for index, file in enumerate(files):
        if not file or file.filename == "":
            raise ValueError("Select a valid file for every image")
        inspection = inspections[index]
        original_filename = inspection.safe_filename
        input_filename = _input_filename(index, original_filename, inspection.suffix)
        input_path = job_folder / input_filename
        file.save(input_path)
        saved_item = {
            "original_filename": original_filename,
            "input_filename": input_filename,
            "input_path": str(input_path),
        }
        if client_ids is not None:
            saved_item["client_image_id"] = client_ids[index]
        saved_items.append(saved_item)
    return saved_items


def save_staged_source(source, job_folder: Path, index: int) -> dict:
    original_filename = safe_basename(source.original_filename) or f"image_{index + 1}"
    suffix = suffix_for_format(source.image_format, original_filename)
    input_filename = _input_filename(index, original_filename, suffix)
    input_path = job_folder / input_filename
    shutil.copyfile(source.original_path, input_path)
    return {
        "original_filename": original_filename,
        "input_filename": input_filename,
        "input_path": str(input_path),
    }


def _input_filename(index: int, original_filename: str, suffix: str) -> str:
    stem = os.path.splitext(original_filename)[0] or f"image_{index + 1}"
    safe_output_name = secure_filename(f"{stem}{suffix}") or f"image_{index + 1}{suffix}"
    return f"input_{index + 1}_{os.urandom(8).hex()}_{safe_output_name}"


def discard_unsubmitted_job(job_store, job_id: str, job_folder: Path) -> None:
    job_store.delete_job(job_id)
    shutil.rmtree(job_folder, ignore_errors=True)
