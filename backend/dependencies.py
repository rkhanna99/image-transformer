"""Typed request-scoped runtime and service providers."""

from fastapi import Depends, Request

from runtime import ApplicationRuntime
from services.job_results import JobResultsService
from services.job_submission import JobSubmissionService
from services.location import LocationService
from services.palette_exports import PaletteExportService
from services.preview_source_store import PreviewSourceStore
from services.previews import PreviewService
from services.qr_generation import QrGenerationService


def get_runtime(request: Request) -> ApplicationRuntime:
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise RuntimeError("The ASGI application runtime is not serving requests")
    return runtime


def get_preview_service(runtime: ApplicationRuntime = Depends(get_runtime)) -> PreviewService:
    return runtime.preview_service


def get_preview_source_store(runtime: ApplicationRuntime = Depends(get_runtime)) -> PreviewSourceStore:
    return runtime.preview_source_store


def get_job_submission(runtime: ApplicationRuntime = Depends(get_runtime)) -> JobSubmissionService:
    return runtime.job_submission


def get_job_results(runtime: ApplicationRuntime = Depends(get_runtime)) -> JobResultsService:
    return runtime.job_results


def get_palette_exports(runtime: ApplicationRuntime = Depends(get_runtime)) -> PaletteExportService:
    return runtime.palette_exports


def get_qr_generation(runtime: ApplicationRuntime = Depends(get_runtime)) -> QrGenerationService:
    return runtime.qr_generation


def get_location_service(runtime: ApplicationRuntime = Depends(get_runtime)) -> LocationService:
    return runtime.location_service
