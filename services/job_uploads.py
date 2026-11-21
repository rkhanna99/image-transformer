"""Location and shutdown cleanup of generated job files."""

import logging
import os
from pathlib import Path
import re
import shutil


logger = logging.getLogger(__name__)
_DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "static" / "uploads" / "jobs"


def upload_root() -> Path:
    return Path(os.environ.get("TOOLKIT_UPLOAD_ROOT", _DEFAULT_ROOT)).resolve()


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
        except OSError:
            logger.exception("Could not remove job artifacts in %s", entry)
    logger.info("Removed %d job upload directories from %s", removed, root)
