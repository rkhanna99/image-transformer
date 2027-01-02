"""FastAPI application factory, intentionally separate from the Flask launcher."""

from collections.abc import Callable, Iterable

from fastapi import APIRouter, FastAPI
from starlette.types import Lifespan

from backend.api.errors import install_error_handlers
from backend.config import (
    LifecycleMode,
    coerce_lifecycle_mode,
    runtime_settings_from_environment,
    test_metrics_enabled,
)
from backend.lifespan import create_lifespan
from runtime import RuntimeSettings


Geocoder = Callable[[str], tuple[float, float]]


def create_app(
    settings: RuntimeSettings | None = None,
    *,
    lifespan: Lifespan[FastAPI] | None = None,
    routers: Iterable[APIRouter] | None = None,
    mode: LifecycleMode | str | None = None,
    geocoder: Geocoder | None = None,
) -> FastAPI:
    """Create the isolated ASGI candidate without starting its runtime."""
    runtime_settings = settings if settings is not None else runtime_settings_from_environment()
    lifecycle_mode = coerce_lifecycle_mode(mode)
    app_lifespan = (
        lifespan
        if lifespan is not None
        else create_lifespan(runtime_settings, lifecycle_mode, geocoder=geocoder)
    )
    app = FastAPI(
        title="Image Transformer API",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=app_lifespan,
    )
    app.state.runtime_settings = runtime_settings
    app.state.lifecycle_mode = lifecycle_mode
    app.state.test_metrics_enabled = test_metrics_enabled()
    install_error_handlers(app)
    for router in routers or ():
        app.include_router(router)
    return app
