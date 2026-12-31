"""Location and shutdown cleanup of generated job files."""

import logging
import os
from pathlib import Path
import re
import shutil


logger = logging.getLogger(__name__)
_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def upload_root(project_root: Path | None = None) -> Path:
    configured_root = os.environ.get("TOOLKIT_UPLOAD_ROOT")
    if configured_root is None:
        configured_root = str(Path(project_root or _PROJECT_ROOT) / "data" / "artifacts" / "jobs")
    return Path(configured_root).expanduser().resolve()


def clear_job_uploads(root: Path) -> None:
    """Remove the directories created by JobStore's UUID-based jobs."""
    if not root.is_dir():
        return
    removed = 0
    for entry in root.iterdir():
        if not re.fullmatch(r"[0-9a-f]{32}", entry.name):
            continue
        try:
            if entry.is_symlink():
                entry.unlink()
            elif entry.is_dir():
                shutil.rmtree(entry)
            else:
                continue
            removed += 1
        except OSError as exc:
            logger.warning(
                "Job artifact cleanup failed event=job_artifact_cleanup_failed error_class=%s",
                type(exc).__name__,
            )
    logger.info("Removed %d job upload directories", removed)
