"""Flask application factory and local development server."""

import logging
import os
from pathlib import Path
import secrets

from flask import Flask, abort, jsonify, render_template, request
from livereload import Server
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import safe_join

from routers.jobs import create_jobs_blueprint
from routers.location import create_location_blueprint
from routers.pages import create_test_metrics_blueprint, pages
from routers.palette import create_palette_blueprint
from routers.previews import create_previews_blueprint
from routers.qr import create_qr_blueprint
from runtime import RuntimeSettings, create_runtime
from services.job_uploads import upload_root
from services.image_intake import DEFAULT_MAX_IMAGE_PIXELS
from services.preview_source_store import DEFAULT_MAX_SOURCE_BYTES


DEFAULT_MAX_REQUEST_BYTES = 256 * 1024 * 1024


logger = logging.getLogger("image_transformer.app")
PROJECT_ROOT = Path(__file__).resolve().parent
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


def create_app(config: dict | None = None, *, serves_requests: bool | None = None) -> Flask:
    overrides = config or {}
    project_root = Path(overrides.get("PROJECT_ROOT", PROJECT_ROOT)).resolve()
    configured_upload_root = overrides.get("TOOLKIT_UPLOAD_ROOT", upload_root(project_root))
    configured_upload_directory = Path(configured_upload_root).expanduser().absolute()
    upload_directory = configured_upload_directory.resolve()
    job_store_directory = Path(
        overrides.get(
            "TOOLKIT_JOB_STORE",
            os.getenv("TOOLKIT_JOB_STORE", str(project_root / "data" / "jobs")),
        )
    ).resolve()
    configured_preview_root = Path(
        overrides.get(
            "TOOLKIT_PREVIEW_ROOT",
            os.getenv(
                "TOOLKIT_PREVIEW_ROOT",
                str(Path(os.getenv("TMPDIR", "/tmp")) / "image-transformer-preview-sources"),
            ),
        )
    ).expanduser()
    if not configured_preview_root.is_absolute():
        configured_preview_root = Path.cwd() / configured_preview_root
    preview_source_directory = (
        configured_preview_root.parent.resolve(strict=False) / configured_preview_root.name
    )

    app = Flask(
        "image_transformer",
        static_folder=str(project_root / "static"),
        template_folder=str(project_root / "templates"),
        root_path=str(project_root),
    )
    app.config.update(
        SECRET_KEY=overrides.get("SECRET_KEY", os.getenv("SECRET_KEY") or secrets.token_hex(32)),
        PROJECT_ROOT=str(project_root),
        TOOLKIT_UPLOAD_ROOT=str(upload_directory),
        TOOLKIT_UPLOAD_ROOT_CONFIGURED=str(configured_upload_directory),
        TOOLKIT_JOB_STORE=str(job_store_directory),
        TOOLKIT_PREVIEW_ROOT=str(preview_source_directory),
        TOOLKIT_PREVIEW_TTL_SECONDS=int(
            overrides.get("TOOLKIT_PREVIEW_TTL_SECONDS", os.getenv("TOOLKIT_PREVIEW_TTL_SECONDS", 30 * 60))
        ),
        TOOLKIT_PREVIEW_MAX_SOURCE_BYTES=int(
            overrides.get(
                "TOOLKIT_PREVIEW_MAX_SOURCE_BYTES",
                os.getenv("TOOLKIT_PREVIEW_MAX_SOURCE_BYTES", DEFAULT_MAX_SOURCE_BYTES),
            )
        ),
        TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS=int(
            overrides.get(
                "TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS",
                os.getenv("TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS", DEFAULT_MAX_IMAGE_PIXELS),
            )
        ),
        TOOLKIT_PREVIEW_MAX_TOTAL_BYTES=int(
            overrides.get(
                "TOOLKIT_PREVIEW_MAX_TOTAL_BYTES",
                os.getenv("TOOLKIT_PREVIEW_MAX_TOTAL_BYTES", 1024 * 1024 * 1024),
            )
        ),
        TOOLKIT_PREVIEW_MAX_SOURCES=int(
            overrides.get(
                "TOOLKIT_PREVIEW_MAX_SOURCES",
                os.getenv("TOOLKIT_PREVIEW_MAX_SOURCES", 20),
            )
        ),
        TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE=int(
            overrides.get(
                "TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE",
                os.getenv("TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE", 1200),
            )
        ),
        TOOLKIT_JOB_WORKERS=overrides.get(
            "TOOLKIT_JOB_WORKERS",
            os.getenv("TOOLKIT_JOB_WORKERS"),
        ),
        TOOLKIT_TEST_METRICS=overrides.get(
            "TOOLKIT_TEST_METRICS",
            os.getenv("TOOLKIT_TEST_METRICS", "0"),
        ),
        DEV=overrides.get("DEV", os.getenv("DEV", "0")),
        FLASK_ENV=overrides.get("FLASK_ENV", os.getenv("FLASK_ENV", "")),
        FLASK_DEBUG=overrides.get("FLASK_DEBUG", os.getenv("FLASK_DEBUG", "true")),
        TOOLKIT_RELOAD=overrides.get("TOOLKIT_RELOAD", os.getenv("TOOLKIT_RELOAD", "0")),
        MAX_CONTENT_LENGTH=int(
            overrides.get(
                "MAX_CONTENT_LENGTH",
                overrides.get(
                    "TOOLKIT_MAX_REQUEST_BYTES",
                    os.getenv("TOOLKIT_MAX_REQUEST_BYTES", DEFAULT_MAX_REQUEST_BYTES),
                ),
            )
        ),
        MAX_FORM_MEMORY_SIZE=int(
            overrides.get(
                "MAX_FORM_MEMORY_SIZE",
                overrides.get("TOOLKIT_MAX_FORM_MEMORY_BYTES", os.getenv("TOOLKIT_MAX_FORM_MEMORY_BYTES", 1024 * 1024)),
            )
        ),
        MAX_FORM_PARTS=int(
            overrides.get("MAX_FORM_PARTS", overrides.get("TOOLKIT_MAX_FORM_PARTS", os.getenv("TOOLKIT_MAX_FORM_PARTS", 128)))
        ),
        SEND_FILE_MAX_AGE_DEFAULT=3600,
    )
    app.config.update(overrides)
    app.secret_key = app.config["SECRET_KEY"]

    worker_count = app.config["TOOLKIT_JOB_WORKERS"]
    settings = RuntimeSettings(
        project_root=project_root,
        upload_root=upload_directory,
        job_store_root=job_store_directory,
        preview_source_root=preview_source_directory,
        preview_ttl_seconds=app.config["TOOLKIT_PREVIEW_TTL_SECONDS"],
        preview_max_source_bytes=app.config["TOOLKIT_PREVIEW_MAX_SOURCE_BYTES"],
        preview_max_source_pixels=app.config["TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS"],
        preview_max_total_bytes=app.config["TOOLKIT_PREVIEW_MAX_TOTAL_BYTES"],
        preview_max_sources=app.config["TOOLKIT_PREVIEW_MAX_SOURCES"],
        preview_display_max_edge=app.config["TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE"],
        job_workers=int(worker_count) if worker_count else None,
    )
    if serves_requests is None:
        serves_requests = not app.config["TESTING"]
    runtime = create_runtime(settings, serves_requests=serves_requests)
    app.extensions["image_transformer"] = runtime

    app.register_blueprint(pages)
    app.register_blueprint(create_jobs_blueprint(runtime))
    app.register_blueprint(create_location_blueprint(runtime))
    app.register_blueprint(create_previews_blueprint(runtime))
    app.register_blueprint(create_palette_blueprint(runtime))
    app.register_blueprint(create_qr_blueprint(runtime))

    @app.before_request
    def exclude_private_uploads_from_static():
        if request.endpoint != "static":
            return None
        filename = (request.view_args or {}).get("filename")
        if not isinstance(filename, str):
            abort(404)
        static_root = Path(app.static_folder).absolute()
        candidate = safe_join(str(static_root), filename)
        if candidate is None:
            abort(404)

        candidate_path = Path(candidate).absolute()
        public_ui_root = static_root / "ui"
        try:
            candidate_path.relative_to(public_ui_root)
        except ValueError:
            abort(404)

        current_path = candidate_path
        while current_path != static_root.parent:
            if current_path.is_symlink():
                abort(404)
            if current_path == static_root:
                break
            current_path = current_path.parent

        candidate_paths = (candidate_path, candidate_path.resolve(strict=False))
        private_roots = (
            Path(app.config["TOOLKIT_UPLOAD_ROOT_CONFIGURED"]).absolute(),
            Path(app.config["TOOLKIT_UPLOAD_ROOT"]).resolve(strict=False),
            Path(app.config["TOOLKIT_JOB_STORE"]).resolve(strict=False),
            Path(app.config["TOOLKIT_PREVIEW_ROOT"]).resolve(strict=False),
        )
        for candidate_path in candidate_paths:
            for upload_path in private_roots:
                try:
                    candidate_path.relative_to(upload_path)
                except ValueError:
                    continue
                abort(404)
        return None

    @app.after_request
    def private_result_delivery_headers(response):
        if request.endpoint in {
            "pages.job_asset",
            "jobs.download_file",
            "jobs.download_all_files",
        }:
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        if (
            request.endpoint == "static"
            and request.method in {"GET", "HEAD"}
            and response.status_code in {200, 206}
        ):
            filename = (request.view_args or {}).get("filename")
            if isinstance(filename, str) and filename.startswith("ui/") and filename.endswith(".js"):
                response.headers["Content-Type"] = "text/javascript; charset=utf-8"
        return response

    if str(app.config["TOOLKIT_TEST_METRICS"]).lower() in {"1", "true"}:
        app.register_blueprint(create_test_metrics_blueprint(runtime))

    @app.errorhandler(RequestEntityTooLarge)
    def request_too_large(_exc):
        if request.method == "POST" and request.path == "/palette":
            return render_template(
                "palette_validation.html",
                error="The uploaded request is too large. Please reduce the image or choose another.",
                num_colors="",
            ), 413
        return jsonify({"error": "The uploaded request is too large. Reduce its size and try again."}), 413

    return app


def run_server(app: Flask) -> None:
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 5000))
    dev_mode = os.getenv("DEV", os.getenv("FLASK_ENV", "")).lower() in {
        "1",
        "true",
        "dev",
        "development",
    }
    python_reload = not dev_mode and os.getenv("TOOLKIT_RELOAD", "0").lower() in {
        "1",
        "true",
    }
    if dev_mode:
        logger.info("Starting development server with live reload enabled")
        server = Server(app.wsgi_app)
        server.watch("templates/palette_validation.html")
        server.serve(
            host=host,
            debug=os.getenv("FLASK_DEBUG", "true").lower() in {"1", "true"},
            port=port,
        )
    else:
        logger.info(
            "Starting Flask server with Python reload %s",
            "enabled" if python_reload else "disabled",
        )
        app.run(
            host=host,
            port=port,
            use_reloader=python_reload,
            reloader_type="stat",
        )
