"""Admission and ownership transfer for metadata and border exports."""

from contextlib import ExitStack
import logging
from pathlib import Path

from processing_scripts.metadata_renderers import MetadataRenderOptions
from services import job_artifacts
from services.image_intake import ImageInspection, inspect_image
from services.job_queue import JobQueue
from services.job_store import JobStore
from services.preview_analysis import PreviewAnalysisCache
from services.preview_source_store import PreviewSourceStore


logger = logging.getLogger("image_transformer.jobs")


class JobSubmissionService:
    def __init__(
        self,
        job_store: JobStore,
        job_queue: JobQueue,
        preview_source_store: PreviewSourceStore,
        preview_analysis_cache: PreviewAnalysisCache,
        upload_root: Path,
    ):
        self.job_store = job_store
        self.job_queue = job_queue
        self.preview_source_store = preview_source_store
        self.preview_analysis_cache = preview_analysis_cache
        self.upload_root = upload_root

    def submit_single_metadata(self, payload, upload, workspace_id: str) -> dict:
        if payload.sourceId and upload:
            raise ValueError("Provide either an uploaded image or a staged source, not both")
        if not payload.sourceId and not upload:
            raise ValueError("No file uploaded")

        inspections = self._inspect_uploads([upload]) if upload is not None else []

        with ExitStack() as leases:
            source = (
                leases.enter_context(
                    self.preview_source_store.lease(payload.sourceId, workspace_id)
                )
                if payload.sourceId
                else None
            )
            job = self.job_store.create_job(
                job_type="metadata",
                source="metadata",
                total_items=1,
            )
            job_folder = None
            accepted = False
            try:
                job_folder = job_artifacts.create_job_folder(self.upload_root, job["id"])
                options = MetadataRenderOptions.from_mapping(payload.as_form())
                saved_item = (
                    job_artifacts.save_staged_source(source, job_folder, 0)
                    if source is not None
                    else job_artifacts.save_uploaded_files(
                        [upload], job_folder, inspections=inspections
                    )[0]
                )
                item = {
                    **saved_item,
                    "form": payload.as_form(),
                    "client_image_id": payload.clientImageId,
                }
                if source is not None:
                    item["prepared_metadata"] = self.preview_analysis_cache.raw_metadata(source)
                    if options.show_color_strip:
                        item["prepared_palette"] = self.preview_analysis_cache.cached_palette(
                            source.source_id,
                            original_style=options.style == "original",
                            count=7 if options.style == "original" else 6,
                        )
                items = [item]
                logger.info(
                    "Submitting metadata job_id=%s items=%s source=single",
                    job["id"],
                    len(items),
                )
                self.job_queue.submit_metadata_job(job["id"], str(job_folder), items)
                accepted = True
            except Exception:
                if not accepted:
                    self._discard(job["id"], job_folder)
                raise
        return self.job_queue.refresh_job(job["id"]) or job

    def submit_metadata_batch(self, payload, uploads, workspace_id: str) -> dict:
        if not payload.images:
            raise ValueError("At least one image is required")

        inspections = self._inspect_uploads(uploads)

        with ExitStack() as leases:
            staged_sources = {}
            for source_id in dict.fromkeys(
                image.sourceId for image in payload.images if image.sourceId
            ):
                staged_sources[source_id] = leases.enter_context(
                    self.preview_source_store.lease(source_id, workspace_id)
                )

            job = self.job_store.create_job(
                job_type="metadata",
                source="metadata",
                total_items=len(payload.images),
            )
            job_folder = None
            accepted = False
            try:
                job_folder = job_artifacts.create_job_folder(self.upload_root, job["id"])
                saved_uploads = job_artifacts.save_uploaded_files(
                    uploads,
                    job_folder,
                    inspections=inspections,
                )
                uploaded_by_index = {
                    index: item for index, item in enumerate(saved_uploads)
                }
                items = []
                for index, image_payload in enumerate(payload.images):
                    if image_payload.sourceId:
                        source = staged_sources[image_payload.sourceId]
                        saved_item = job_artifacts.save_staged_source(
                            source,
                            job_folder,
                            index,
                        )
                        options = MetadataRenderOptions.from_mapping(
                            image_payload.as_form()
                        )
                        saved_item["prepared_metadata"] = (
                            self.preview_analysis_cache.raw_metadata(source)
                        )
                        if options.show_color_strip:
                            saved_item["prepared_palette"] = (
                                self.preview_analysis_cache.cached_palette(
                                    source.source_id,
                                    original_style=options.style == "original",
                                    count=7 if options.style == "original" else 6,
                                )
                            )
                    else:
                        saved_item = uploaded_by_index[image_payload.fileIndex]
                    items.append({
                        **saved_item,
                        "form": image_payload.as_form(),
                        "client_image_id": image_payload.clientImageId,
                    })

                logger.info(
                    "Submitting metadata job_id=%s items=%s source=batch",
                    job["id"],
                    len(items),
                )
                self.job_queue.submit_metadata_job(job["id"], str(job_folder), items)
                accepted = True
            except Exception:
                if not accepted:
                    self._discard(job["id"], job_folder)
                raise
        return self.job_queue.refresh_job(job["id"]) or job

    def submit_border(self, payload, uploads, workspace_id: str) -> dict:
        total_items = (
            len(payload.sourceIds)
            if payload.sourceIds is not None
            else len(uploads)
        )
        if total_items < 1:
            raise ValueError("No file uploaded")

        inspections = self._inspect_uploads(uploads)

        with ExitStack() as leases:
            staged_sources = {}
            for source_id in dict.fromkeys(
                value for value in (payload.sourceIds or []) if value
            ):
                staged_sources[source_id] = leases.enter_context(
                    self.preview_source_store.lease(source_id, workspace_id)
                )

            job = self.job_store.create_job(
                job_type="border",
                source="border",
                total_items=total_items,
            )
            job_folder = None
            accepted = False
            try:
                job_folder = job_artifacts.create_job_folder(self.upload_root, job["id"])
                uploaded_items = job_artifacts.save_uploaded_files(
                    uploads,
                    job_folder,
                    payload.clientImageIds if payload.sourceIds is None else None,
                    inspections=inspections,
                )
                items = []
                if payload.sourceIds is None:
                    items = uploaded_items
                else:
                    uploaded_by_index = {
                        index: item for index, item in enumerate(uploaded_items)
                    }
                    file_index = 0
                    for index, source_id in enumerate(payload.sourceIds):
                        if source_id:
                            item = job_artifacts.save_staged_source(
                                staged_sources[source_id],
                                job_folder,
                                index,
                            )
                        else:
                            item = uploaded_by_index[file_index]
                            file_index += 1
                        if payload.clientImageIds is not None:
                            item["client_image_id"] = payload.clientImageIds[index]
                        items.append(item)

                logger.info(
                    "Submitting border job_id=%s items=%s border_size=%s aspect_ratio=%s",
                    job["id"],
                    len(items),
                    payload.borderSize,
                    payload.aspectRatio,
                )
                self.job_queue.submit_border_job(
                    job["id"],
                    str(job_folder),
                    items,
                    payload.borderSize,
                    payload.aspectRatio,
                )
                accepted = True
            except Exception:
                if not accepted:
                    self._discard(job["id"], job_folder)
                raise
        return self.job_queue.refresh_job(job["id"]) or job

    def _discard(self, job_id: str, job_folder: Path | None) -> None:
        if job_folder is None:
            self.job_store.delete_job(job_id)
            return
        job_artifacts.discard_unsubmitted_job(self.job_store, job_id, job_folder)

    def _inspect_uploads(self, uploads) -> list[ImageInspection]:
        return [
            inspect_image(
                upload.stream,
                upload.filename,
                max_bytes=self.preview_source_store.max_source_bytes,
                max_pixels=self.preview_source_store.max_source_pixels,
            )
            for upload in uploads
        ]
