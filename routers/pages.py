"""Browser shell, health, and saved-result page routes."""

from pathlib import Path

from flask import Blueprint, current_app, jsonify, redirect, send_file, send_from_directory, url_for

from services.job_results import JobArtifactsExpired


pages = Blueprint("pages", __name__)


@pages.get("/")
def home():
    return frontend_shell()


@pages.get("/healthz")
def healthcheck():
    return jsonify({"status": "ok"})


@pages.get("/static/uploads/jobs/<job_id>/<path:filename>")
def job_asset(job_id: str, filename: str):
    results = current_app.extensions["image_transformer"].job_results
    try:
        job = results.for_download(job_id)
        if job is None:
            return jsonify({"error": "Result not found"}), 404
        artifact = results.artifact_path(job, filename, role="inline")
    except JobArtifactsExpired:
        return jsonify({
            "error": "These job files are no longer available. Upload the original and generate again."
        }), 410
    if artifact is None:
        return jsonify({"error": "Result not found"}), 404
    try:
        return send_file(artifact)
    except FileNotFoundError:
        return jsonify({
            "error": "These job files are no longer available. Upload the original and generate again."
        }), 410


def frontend_shell():
    index_path = Path(current_app.root_path) / "static" / "ui" / "index.html"
    if not index_path.is_file():
        return "The frontend build is missing. Build the React application and try again.", 503
    response = send_from_directory(str(index_path.parent), index_path.name)
    response.headers["Cache-Control"] = "no-store"
    return response


@pages.get("/metadata")
def upload_form():
    return frontend_shell()


@pages.get("/border")
def border_form():
    return frontend_shell()


@pages.get("/palette")
def palette_page():
    return frontend_shell()


@pages.get("/qr-code")
def qr_code_form():
    return frontend_shell()


@pages.get("/results")
def legacy_results_page():
    return redirect(url_for("pages.home"))


@pages.get("/results/<job_id>")
def results_page(job_id: str):
    return frontend_shell()


def create_test_metrics_blueprint(runtime):
    """Expose isolated counters only when test metrics are enabled."""
    metrics = Blueprint("test_metrics", __name__)

    @metrics.get("/__test__/preview-metrics")
    def preview_test_metrics():
        return jsonify({
            "sources": runtime.preview_source_store.metrics,
            "analysis": runtime.preview_analysis_cache.metrics,
            "jobs": len(list(runtime.job_store.root.glob("*.json"))),
        })

    return metrics
