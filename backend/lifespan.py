"""Serving ownership for one ASGI application process."""

from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from starlette.types import Lifespan

from backend.config import LifecycleMode
from runtime import ApplicationRuntime, RuntimeSettings, create_runtime


Geocoder = Callable[[str], tuple[float, float]]


def create_lifespan(
    settings: RuntimeSettings,
    mode: LifecycleMode,
    *,
    geocoder: Geocoder | None = None,
) -> Lifespan[FastAPI]:
    """Build a lifespan that owns one runtime only while this process serves."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not mode.serves_requests:
            yield
            return

        # If construction or recovery fails, do not run final production expiry.
        runtime: ApplicationRuntime = create_runtime(
            settings,
            serves_requests=True,
            geocoder=geocoder,
        )
        app.state.runtime = runtime
        completed_normally = False
        try:
            yield
            completed_normally = True
        finally:
            try:
                runtime.close(
                    clear_artifacts=mode.clears_artifacts_on_shutdown and completed_normally,
                    wait=True,
                )
            finally:
                app.state.runtime = None

    return lifespan
