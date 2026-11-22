"""Session-scoped identifiers used by browser workspace routes."""

import secrets

from flask import session


def preview_workspace_id() -> str:
    workspace_id = session.get("preview_workspace_id")
    if not isinstance(workspace_id, str):
        workspace_id = secrets.token_urlsafe(32)
        session["preview_workspace_id"] = workspace_id
    return workspace_id
