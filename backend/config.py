"""Pure environment translation for the ASGI candidate."""

from enum import Enum
import os
from pathlib import Path
from typing import Mapping

from runtime import RuntimeSettings
from services.job_uploads import upload_root


class LifecycleMode(str, Enum):
    """Explicit startup and shutdown policy for one ASGI process."""

    PRODUCTION = "production"
    DEVELOPMENT = "development"
    TEST = "test"
    RELOAD_SUPERVISOR = "reload-supervisor"

    @property
    def serves_requests(self) -> bool:
        return self is not LifecycleMode.RELOAD_SUPERVISOR

    @property
    def clears_artifacts_on_shutdown(self) -> bool:
        return self is LifecycleMode.PRODUCTION


def _configured_value(
    name: str,
    default: object,
    overrides: Mapping[str, object] | None,
) -> object:
    if overrides is not None and name in overrides:
        return overrides[name]
    return os.environ.get(name, default)


def _configured_path(
    name: str,
    default: str | Path,
    overrides: Mapping[str, object] | None,
) -> Path:
    value = _configured_value(name, default, overrides)
    return Path(value).expanduser().resolve()


def _configured_preview_path(
    name: str,
    default: str | Path,
    overrides: Mapping[str, object] | None,
) -> Path:
    """Resolve parent aliases while preserving a final symlink for validation."""
    value = Path(_configured_value(name, default, overrides)).expanduser()
    if not value.is_absolute():
        value = Path.cwd() / value
    return value.parent.resolve(strict=False) / value.name


def _configured_int(
    name: str,
    default: int,
    overrides: Mapping[str, object] | None,
) -> int:
    value = _configured_value(name, default, overrides)
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer") from None


def runtime_settings_from_environment(
    overrides: Mapping[str, object] | None = None,
) -> RuntimeSettings:
    """Translate current Flask storage names and limits without touching storage."""
    project_default = Path(__file__).resolve().parents[1]
    project_is_explicit = (
        overrides is not None and "PROJECT_ROOT" in overrides
    ) or "PROJECT_ROOT" in os.environ
    project_root = _configured_path("PROJECT_ROOT", project_default, overrides)

    if overrides is not None and "TOOLKIT_UPLOAD_ROOT" in overrides:
        configured_upload_root = overrides["TOOLKIT_UPLOAD_ROOT"]
    elif "TOOLKIT_UPLOAD_ROOT" in os.environ:
        configured_upload_root = os.environ["TOOLKIT_UPLOAD_ROOT"]
    elif project_is_explicit:
        configured_upload_root = project_root / "data" / "artifacts" / "jobs"
    else:
        # Use the existing adapter so the production default can move independently.
        configured_upload_root = upload_root()

    job_store_default = project_root / "data" / "jobs"
    preview_default = Path(os.environ.get("TMPDIR", "/tmp")) / "image-transformer-preview-sources"
    worker_value = _configured_value("TOOLKIT_JOB_WORKERS", None, overrides)
    try:
        job_workers = None if worker_value in (None, "") else int(worker_value)
    except (TypeError, ValueError):
        raise ValueError("TOOLKIT_JOB_WORKERS must be an integer") from None

    return RuntimeSettings(
        project_root=project_root,
        upload_root=Path(configured_upload_root).expanduser().resolve(),
        job_store_root=_configured_path("TOOLKIT_JOB_STORE", job_store_default, overrides),
        preview_source_root=_configured_preview_path("TOOLKIT_PREVIEW_ROOT", preview_default, overrides),
        preview_ttl_seconds=_configured_int(
            "TOOLKIT_PREVIEW_TTL_SECONDS", RuntimeSettings.preview_ttl_seconds, overrides
        ),
        preview_max_source_bytes=_configured_int(
            "TOOLKIT_PREVIEW_MAX_SOURCE_BYTES", RuntimeSettings.preview_max_source_bytes, overrides
        ),
        preview_max_source_pixels=_configured_int(
            "TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS", RuntimeSettings.preview_max_source_pixels, overrides
        ),
        preview_max_total_bytes=_configured_int(
            "TOOLKIT_PREVIEW_MAX_TOTAL_BYTES", RuntimeSettings.preview_max_total_bytes, overrides
        ),
        preview_max_sources=_configured_int(
            "TOOLKIT_PREVIEW_MAX_SOURCES", RuntimeSettings.preview_max_sources, overrides
        ),
        preview_display_max_edge=_configured_int(
            "TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE", RuntimeSettings.preview_display_max_edge, overrides
        ),
        job_workers=job_workers,
    )


def _enabled(value: object) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def test_metrics_enabled(overrides: Mapping[str, object] | None = None) -> bool:
    return _enabled(_configured_value("TOOLKIT_TEST_METRICS", "0", overrides))


def lifecycle_mode_from_environment(
    overrides: Mapping[str, object] | None = None,
) -> LifecycleMode:
    explicit_mode = _configured_value("TOOLKIT_ASGI_MODE", "", overrides)
    if str(explicit_mode).strip():
        try:
            return LifecycleMode(str(explicit_mode).strip().lower())
        except ValueError:
            raise ValueError("TOOLKIT_ASGI_MODE must name a supported lifecycle mode") from None

    if _enabled(_configured_value("TESTING", "0", overrides)):
        return LifecycleMode.TEST

    # Preserve results unless production cleanup is explicitly selected.
    return LifecycleMode.DEVELOPMENT


def coerce_lifecycle_mode(mode: LifecycleMode | str | None) -> LifecycleMode:
    if mode is None:
        return lifecycle_mode_from_environment()
    if isinstance(mode, LifecycleMode):
        return mode
    try:
        return LifecycleMode(str(mode).strip().lower())
    except ValueError:
        raise ValueError("mode must name a supported lifecycle mode") from None
