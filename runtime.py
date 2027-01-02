"""Per-application services and their background lifecycle."""

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Callable

from processing_scripts.helpers import get_coordinates_from_address
from services.job_queue import JobQueue
from services.job_results import JobResultsService
from services.job_store import JobStore
from services.job_submission import JobSubmissionService
from services.job_uploads import clear_job_uploads
from services.location import LocationService
from services.palette_exports import PaletteExportService
from services.preview_analysis import PreviewAnalysisCache
from services.preview_source_store import DEFAULT_MAX_SOURCE_BYTES, PreviewSourceStore
from services.previews import PreviewService
from services.qr_generation import QrGenerationService
from services.transient_inputs import TransientInputOwner


@dataclass(frozen=True)
class RuntimeSettings:
    project_root: Path
    upload_root: Path
    job_store_root: Path
    preview_source_root: Path
    preview_ttl_seconds: int = 30 * 60
    preview_max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES
    preview_max_source_pixels: int = 100_000_000
    preview_max_total_bytes: int = 1024 * 1024 * 1024
    preview_max_sources: int = 20
    preview_display_max_edge: int = 1200
    job_workers: int | None = None


@dataclass
class ApplicationRuntime:
    settings: RuntimeSettings
    job_store: JobStore
    job_queue: JobQueue
    preview_source_store: PreviewSourceStore
    preview_analysis_cache: PreviewAnalysisCache
    preview_compute_slot: threading.BoundedSemaphore
    metadata_preview_slot: threading.BoundedSemaphore
    preview_service: PreviewService
    job_submission: JobSubmissionService
    job_results: JobResultsService
    palette_exports: PaletteExportService
    qr_generation: QrGenerationService
    location_service: LocationService

    @property
    def location_lookup(self):
        return self.location_service.lookup

    @property
    def project_root(self) -> Path:
        return self.settings.project_root

    @property
    def upload_root(self) -> Path:
        return self.settings.upload_root

    @property
    def job_store_root(self) -> Path:
        return self.settings.job_store_root

    @property
    def preview_source_root(self) -> Path:
        return self.settings.preview_source_root

    def close(self, *, clear_artifacts: bool = False, wait: bool = True) -> None:
        self.job_queue.shutdown(wait=wait, cancel_futures=not wait)
        self.preview_source_store.close(wait=wait)
        if clear_artifacts and wait:
            clear_job_uploads(self.upload_root)


def create_runtime(
    settings: RuntimeSettings,
    *,
    serves_requests: bool,
    geocoder: Callable[[str], tuple[float, float]] | None = None,
) -> ApplicationRuntime:
    transient_owner = (
        TransientInputOwner(
            settings.preview_source_root,
            protected_roots=(settings.job_store_root, settings.upload_root),
        )
        if serves_requests
        else None
    )
    preview_source_store = None
    job_queue = None
    try:
        settings.upload_root.mkdir(parents=True, exist_ok=True)
        settings.job_store_root.mkdir(parents=True, exist_ok=True)

        job_store = JobStore(settings.job_store_root)
        if serves_requests:
            job_store.mark_incomplete_jobs_failed()
        job_queue = JobQueue(job_store, max_workers=settings.job_workers)

        preview_source_store = PreviewSourceStore(
            settings.preview_source_root,
            idle_ttl_seconds=settings.preview_ttl_seconds,
            max_source_bytes=settings.preview_max_source_bytes,
            max_source_pixels=settings.preview_max_source_pixels,
            max_total_bytes=settings.preview_max_total_bytes,
            max_sources=settings.preview_max_sources,
            display_max_edge=settings.preview_display_max_edge,
            owner=transient_owner,
        )
        preview_analysis_cache = PreviewAnalysisCache(preview_source_store)
        preview_compute_slot = threading.BoundedSemaphore(1)
        metadata_preview_slot = threading.BoundedSemaphore(1)
        preview_service = PreviewService(
            preview_source_store,
            preview_analysis_cache,
            preview_compute_slot,
            metadata_preview_slot,
        )
        job_submission = JobSubmissionService(
            job_store,
            job_queue,
            preview_source_store,
            preview_analysis_cache,
            settings.upload_root,
        )
        job_results = JobResultsService(job_store, job_queue, settings.upload_root)
        palette_exports = PaletteExportService(
            job_store,
            preview_source_store,
            preview_analysis_cache,
            settings.upload_root,
        )
        qr_generation = QrGenerationService(preview_service)
        geocoder = geocoder or get_coordinates_from_address
        location_service = LocationService(geocoder)

        runtime = ApplicationRuntime(
            settings=settings,
            job_store=job_store,
            job_queue=job_queue,
            preview_source_store=preview_source_store,
            preview_analysis_cache=preview_analysis_cache,
            preview_compute_slot=preview_compute_slot,
            metadata_preview_slot=metadata_preview_slot,
            preview_service=preview_service,
            job_submission=job_submission,
            job_results=job_results,
            palette_exports=palette_exports,
            qr_generation=qr_generation,
            location_service=location_service,
        )
        if serves_requests:
            preview_source_store.start_expiry_sweeper()
        return runtime
    except Exception:
        if job_queue is not None:
            job_queue.shutdown(wait=True, cancel_futures=True)
        if preview_source_store is not None:
            preview_source_store.close(wait=True)
        elif transient_owner is not None:
            transient_owner.close()
        raise
