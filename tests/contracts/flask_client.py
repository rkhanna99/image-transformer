"""A small, isolated HTTP adapter for the Flask contract reference."""

from __future__ import annotations

import io
import logging
import re
import secrets
import shutil
import tempfile
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Iterable
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from .cases import ContractResponse, FilePart, FormPart


class FlaskContractSession:
    """One Flask test client and its private cookie jar."""

    def __init__(self, app):
        self._client = app.test_client()

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        form_parts: Iterable[FormPart | FilePart] | None = None,
        form: dict[str, str] | None = None,
        data: bytes | str | None = None,
        content_type: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> ContractResponse:
        options: dict[str, Any] = {
            "method": method,
            "headers": headers or {},
            "follow_redirects": False,
        }
        upload_streams: list[io.BytesIO] = []
        response = None
        try:
            if json_body is not None:
                options["json"] = json_body
            elif form_parts is not None:
                parts = MultiDict()
                for part in form_parts:
                    if isinstance(part, FilePart):
                        stream = io.BytesIO(part.content)
                        upload_streams.append(stream)
                        parts.add(part.name, (stream, part.filename, part.content_type))
                    else:
                        parts.add(part.name, part.value)
                options["data"] = parts
                options["content_type"] = content_type or "multipart/form-data"
            elif form is not None:
                options["data"] = form
                if content_type is not None:
                    options["content_type"] = content_type
            elif data is not None:
                options["data"] = data
                if content_type is not None:
                    options["content_type"] = content_type
            response = self._client.open(path, **options)
            return ContractResponse(
                status=response.status_code,
                headers={key.lower(): value for key, value in response.headers.items()},
                body=response.get_data(),
            )
        finally:
            if response is not None:
                request = getattr(response, "request", None)
                request_stream = (
                    request.environ.get("wsgi.input")
                    if request is not None
                    else None
                )
                response.close()
                if request_stream is not None:
                    request_stream.close()
            for stream in upload_streams:
                stream.close()


class FlaskContractApp:
    """Create one Flask factory instance with disposable roots and fake providers."""

    def __init__(
        self,
        *,
        metrics_enabled: bool = False,
        geocoder=None,
        build_ui: bool = True,
        max_source_bytes: int = 512,
    ):
        self._storage = tempfile.TemporaryDirectory(prefix="http-contract-")
        self.root = Path(self._storage.name)
        self.project_root = self.root / "project"
        self.job_root = self.root / "jobs"
        self.upload_root = self.root / "uploads" / "jobs"
        self.preview_root = self.root / "previews"
        self.runtime = None
        self._saved_logger_levels: list[tuple[logging.Logger, int]] = []
        self._saved_logging_disable = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            for path in (self.project_root, self.job_root, self.upload_root, self.preview_root):
                path.mkdir(parents=True, exist_ok=True)
            self._prepare_project(self.project_root, build_ui=build_ui)

            if geocoder is None:
                geocoder = FakeGeocoder()
            self.geocoder = geocoder

            # Import only after disposable roots exist. The real factory is wrapped
            # so each test exercises its injectable geocoder seam without network IO.
            import application
            import runtime

            for name in ("image_transformer.app", "image_transformer.jobs"):
                logger = logging.getLogger(name)
                self._saved_logger_levels.append((logger, logger.level))
                logger.setLevel(logging.CRITICAL)

            def create_runtime(settings, *, serves_requests):
                return runtime.create_runtime(
                    settings,
                    serves_requests=serves_requests,
                    geocoder=self.geocoder,
                )

            configuration = {
                "TESTING": True,
                "PROJECT_ROOT": str(self.project_root),
                "TOOLKIT_JOB_STORE": str(self.job_root),
                "TOOLKIT_UPLOAD_ROOT": str(self.upload_root),
                "TOOLKIT_PREVIEW_ROOT": str(self.preview_root),
                "TOOLKIT_PREVIEW_MAX_SOURCE_BYTES": max_source_bytes,
                "TOOLKIT_PREVIEW_MAX_SOURCES": 20,
                "TOOLKIT_JOB_WORKERS": 1,
                "TOOLKIT_TEST_METRICS": "1" if metrics_enabled else "0",
                "SECRET_KEY": secrets.token_hex(32),
            }
            with patch.object(application, "create_runtime", side_effect=create_runtime):
                self.app = application.create_app(configuration, serves_requests=False)
            self.runtime = self.app.extensions["image_transformer"]
            self.session = FlaskContractSession(self.app)
        except BaseException:
            if self.runtime is not None:
                self.runtime.close(wait=True)
            self._restore_logging()
            self._storage.cleanup()
            raise

    @staticmethod
    def _prepare_project(project_root: Path, *, build_ui: bool) -> None:
        template_root = project_root / "templates"
        template_root.mkdir(parents=True, exist_ok=True)
        repository_root = Path(__file__).resolve().parents[2]
        shutil.copyfile(
            repository_root / "templates" / "palette_validation.html",
            template_root / "palette_validation.html",
        )
        if build_ui:
            ui_root = project_root / "static" / "ui"
            asset_root = ui_root / "assets"
            asset_root.mkdir(parents=True, exist_ok=True)
            (ui_root / "index.html").write_text(
                '<!doctype html><html><head><link rel="icon" href="/static/ui/favicon.png">'
                '<script type="module" src="/static/ui/assets/entry.js"></script></head>'
                '<body><div id="root"></div></body></html>',
                encoding="utf-8",
            )
            shutil.copyfile(
                repository_root / "frontend" / "public" / "favicon.png",
                ui_root / "favicon.png",
            )
            (asset_root / "entry.js").write_text(
                'import("/static/ui/assets/lazy.js");',
                encoding="utf-8",
            )
            (asset_root / "lazy.js").write_text("export const fixture = true;", encoding="utf-8")

    def new_session(self) -> FlaskContractSession:
        return FlaskContractSession(self.app)

    def registered_route_pairs(self) -> set[tuple[str, str]]:
        return {
            (method, rule.rule)
            for rule in self.app.url_map.iter_rules()
            if rule.endpoint != "static"
            for method in (rule.methods or ())
            if method in {"GET", "POST", "DELETE"}
        }

    def remove_ui_shell(self) -> None:
        (self.project_root / "static" / "ui" / "index.html").unlink()

    @staticmethod
    def _validate_job_id(job_id: str) -> None:
        if re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
            raise ValueError("Synthetic job fixture requires a generated job identifier")

    def remove_preview_fields(self, job_id: str) -> None:
        self._validate_job_id(job_id)
        record = self.runtime.job_store.load_job(job_id)
        if record is None:
            raise AssertionError("Legacy saved-job fixture disappeared")
        for output in record.get("outputs", []):
            output.pop("preview_filename", None)
            output.pop("preview_path", None)
        self.runtime.job_store.save_job(record)

    def create_empty_succeeded_job(self) -> str:
        record = self.runtime.job_store.create_job("metadata", "metadata", 0)
        self._validate_job_id(record["id"])
        self.runtime.job_store.update_job(record["id"], status="succeeded", outputs=[])
        return record["id"]

    @contextmanager
    def metadata_preview_busy(self):
        from services.previews import PreviewBusy

        with patch.object(
            self.runtime.preview_service,
            "metadata_preview",
            side_effect=PreviewBusy(),
        ):
            yield

    def expire_artifacts(self, job_id: str) -> None:
        """Move a synthetic artifact directory aside to simulate expiry."""
        self._validate_job_id(job_id)
        artifact_dir = self.upload_root / job_id
        if not artifact_dir.is_dir():
            raise AssertionError("Synthetic artifact fixture is unavailable")
        expired_dir = self.upload_root / f".expired-{job_id}"
        artifact_dir.rename(expired_dir)

    def _restore_logging(self) -> None:
        for logger, level in self._saved_logger_levels:
            logger.setLevel(level)
        self._saved_logger_levels.clear()

    def close(self) -> None:
        runtime = getattr(self, "runtime", None)
        if runtime is not None:
            runtime.close(wait=True)
            self.runtime = None
        self._restore_logging()
        self._storage.cleanup()

    def __enter__(self) -> "FlaskContractApp":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


class FakeGeocoder:
    """Deterministic provider stub; no address is sent to an external service."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, address: str) -> tuple[float, float]:
        self.calls.append(address)
        if "provider outage" in address:
            raise RuntimeError("synthetic provider outage")
        return 37.25, -121.875
