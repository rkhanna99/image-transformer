"""Filesystem operations for inputs and generated job artifacts."""

import os
from pathlib import Path
import shutil

from werkzeug.utils import secure_filename


def create_job_folder(upload_root: Path, job_id: str) -> Path:
    job_folder = upload_root / job_id
    job_folder.mkdir(parents=True, exist_ok=True)
    return job_folder


def save_uploaded_files(
    files,
    job_folder: Path,
    client_ids: list[str] | None = None,
) -> list[dict]:
    saved_items = []
    for index, file in enumerate(files):
        if not file or file.filename == "":
            continue
        original_filename = secure_filename(file.filename) or f"image_{index + 1}"
        input_filename = secure_filename(
            f"input_{index + 1}_{os.urandom(8).hex()}_{original_filename}"
        )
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
    original_filename = secure_filename(source.original_filename) or f"image_{index + 1}"
    input_filename = secure_filename(
        f"input_{index + 1}_{os.urandom(8).hex()}_{original_filename}"
    )
    input_path = job_folder / input_filename
    shutil.copyfile(source.original_path, input_path)
    return {
        "original_filename": original_filename,
        "input_filename": input_filename,
        "input_path": str(input_path),
    }


def discard_unsubmitted_job(job_store, job_id: str, job_folder: Path) -> None:
    job_store.delete_job(job_id)
    shutil.rmtree(job_folder, ignore_errors=True)
