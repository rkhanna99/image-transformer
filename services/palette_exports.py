"""Synchronous palette export operations."""

import os
from typing import Any

from werkzeug.utils import secure_filename

from services.image_upload_service import (
    process_color_palette,
    process_color_palette_result,
    save_color_palette_result,
)
from services.job_artifacts import create_job_folder
from services.job_errors import job_error_message
from services.job_store import JobStore
from services.preview_analysis import PreviewAnalysisCache
from services.preview_source_store import PreviewSourceStore


class PaletteExportService:
    def __init__(
        self,
        job_store: JobStore,
        preview_source_store: PreviewSourceStore,
        preview_analysis_cache: PreviewAnalysisCache,
        upload_root,
    ):
        self.job_store = job_store
        self.preview_source_store = preview_source_store
        self.preview_analysis_cache = preview_analysis_cache
        self.upload_root = upload_root

    def legacy_upload(self, image, count: int) -> dict[str, Any]:
        job = self.job_store.create_job(
            job_type="palette",
            source="palette",
            total_items=1,
        )
        try:
            job_folder = create_job_folder(self.upload_root, job["id"])
            output_path = process_color_palette(image, count, str(job_folder))
        except Exception as exc:
            self.job_store.update_job(
                job["id"],
                status="failed",
                error=job_error_message(exc),
            )
            raise

        filename = os.path.basename(output_path)
        return self.job_store.update_job(
            job["id"],
            status="succeeded",
            outputs=[{
                "input_filename": secure_filename(image.filename),
                "output_filename": filename,
                "output_path": output_path,
                "preview_filename": filename,
                "preview_path": output_path,
            }],
        )

    def api_export(
        self,
        *,
        image,
        source_id: str | None,
        workspace_id: str,
        count: int,
        client_id: str | None,
    ) -> dict[str, Any]:
        job = None
        try:
            if source_id:
                with self.preview_source_store.lease(source_id, workspace_id) as source:
                    palette = self.preview_analysis_cache.palette(
                        source,
                        original_style=False,
                        count=count,
                    )
                    input_filename = source.original_filename
                    job = self.job_store.create_job(
                        job_type="palette",
                        source="palette",
                        total_items=1,
                    )
                    job_folder = create_job_folder(self.upload_root, job["id"])
                    result = save_color_palette_result(palette, str(job_folder))
            else:
                input_filename = secure_filename(image.filename)
                job = self.job_store.create_job(
                    job_type="palette",
                    source="palette",
                    total_items=1,
                )
                job_folder = create_job_folder(self.upload_root, job["id"])
                result = process_color_palette_result(image, count, str(job_folder))
        except Exception as exc:
            if job is not None:
                self.job_store.update_job(
                    job["id"],
                    status="failed",
                    error=job_error_message(exc),
                )
            raise

        filename = os.path.basename(result["output_path"])
        output = {
            "input_filename": input_filename,
            "output_filename": filename,
            "output_path": result["output_path"],
            "preview_filename": filename,
            "preview_path": result["output_path"],
            "client_image_id": client_id,
        }
        return self.job_store.update_job(
            job["id"],
            status="succeeded",
            outputs=[output],
            palette=result["palette"],
            error=None,
        )
