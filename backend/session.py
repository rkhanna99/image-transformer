"""Signed, same-origin browser session configuration for the ASGI app."""

from __future__ import annotations

import os
import secrets

from fastapi import FastAPI
from starlette.middleware.sessions import SessionMiddleware

from backend.config import LifecycleMode, coerce_lifecycle_mode


SESSION_COOKIE_NAME = "toolkit_workspace_v2"
SESSION_STATE_KEY = "workspace_id"
SESSION_MAX_AGE_SECONDS = 14 * 24 * 60 * 60


def configure_session_middleware(
    app: FastAPI,
    *,
    mode: LifecycleMode | str | None = None,
    secret_key: str | None = None,
    https_only: bool | None = None,
) -> None:
    """Install the signed workspace cookie with an explicit production key.

    Development and test apps can run over loopback HTTP without a configured
    key. Their generated key is process-local, so callers that need cookie
    continuity across a restart must provide the same key to both apps.
    """
    application_mode = getattr(app.state, "lifecycle_mode", None)
    lifecycle_mode = coerce_lifecycle_mode(
        mode if mode is not None else application_mode
    )
    configured_key = secret_key if secret_key is not None else os.environ.get("SECRET_KEY")
    if configured_key is None or not configured_key.strip():
        if lifecycle_mode is LifecycleMode.PRODUCTION:
            raise RuntimeError("SECRET_KEY must be configured for production sessions")
        configured_key = secrets.token_urlsafe(32)
    if https_only is None:
        https_only = lifecycle_mode is LifecycleMode.PRODUCTION

    app.add_middleware(
        SessionMiddleware,
        secret_key=configured_key,
        session_cookie=SESSION_COOKIE_NAME,
        max_age=SESSION_MAX_AGE_SECONDS,
        path="/",
        same_site="lax",
        https_only=https_only,
    )
