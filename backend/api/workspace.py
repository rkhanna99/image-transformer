"""Request-scoped signed workspace identity."""

from __future__ import annotations

import re
import secrets

from fastapi import Request

from backend.session import SESSION_STATE_KEY


_WORKSPACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")


def get_workspace_id(request: Request) -> str:
    """Return the random workspace ID stored in the signed session cookie."""
    session = request.session
    workspace_id = session.get(SESSION_STATE_KEY)
    if not isinstance(workspace_id, str) or not _WORKSPACE_ID_PATTERN.fullmatch(workspace_id):
        workspace_id = secrets.token_urlsafe(32)
        session.clear()
        session[SESSION_STATE_KEY] = workspace_id
    elif set(session) != {SESSION_STATE_KEY}:
        # Keep the signed state deliberately narrow while preserving a valid ID.
        session.clear()
        session[SESSION_STATE_KEY] = workspace_id
    return workspace_id
