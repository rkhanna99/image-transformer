"""Metadata and border job submission, status, and download routes."""

from flask import Blueprint, jsonify, redirect, request, send_file, url_for

from models.commands import (
    parse_batch_metadata_payload,
    parse_border_payload,
    parse_single_metadata_payload,
)
from routers.presenters import serialize_job
from routers.workspace import preview_workspace_id
from services.image_intake import ImageIntakeInvalid, ImageIntakeTooLarge
from services.job_results import JobArtifactsExpired, JobNotFound
from services.preview_source_store import PreviewSourceNotFound


_EXPIRED_ARTIFACTS_MESSAGE = (
    "These job files are no longer available. Upload the original and generate again."
)


def create_jobs_blueprint(runtime):
    jobs = Blueprint("jobs", __name__)

    def reject_extra_files(allowed_name):
        return any(name != allowed_name for name in request.files.keys())

    def intake_error(exc):
        status = 413 if isinstance(exc, ImageIntakeTooLarge) else 400
        return jsonify({"error": str(exc)}), status

    @jobs.post("/process-image")
    def process_image():
        try:
            payload = parse_single_metadata_payload(request.form)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        image_parts = request.files.getlist("image")
        if reject_extra_files("image") or len(image_parts) > 1:
            return jsonify({"error": "Provide one image file for this request."}), 400
        upload = image_parts[0] if image_parts else None
        if upload is not None and not upload.filename:
            return jsonify({"error": "Select a valid image file."}), 400
        try:
            job = runtime.job_submission.submit_single_metadata(
                payload,
                upload,
                preview_workspace_id(),
            )
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except (ImageIntakeInvalid, ImageIntakeTooLarge) as exc:
            return intake_error(exc)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(serialize_job(job)), 202

    @jobs.post("/process-images")
    def process_images():
        if reject_extra_files("images"):
            return jsonify({"error": "Use the images field for uploaded files."}), 400
        received_files = request.files.getlist("images")
        if any(not file.filename for file in received_files):
            return jsonify({"error": "Select a valid file for every image"}), 400
        uploads = [file for file in received_files if file and file.filename]
        try:
            payload = parse_batch_metadata_payload(request.form, len(uploads))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not payload.images:
            return jsonify({"error": "At least one image is required"}), 400
        try:
            job = runtime.job_submission.submit_metadata_batch(
                payload,
                uploads,
                preview_workspace_id(),
            )
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except (ImageIntakeInvalid, ImageIntakeTooLarge) as exc:
            return intake_error(exc)
        return jsonify(serialize_job(job)), 202

    @jobs.post("/white-border")
    def white_border():
        if reject_extra_files("images"):
            return jsonify({"error": "Use the images field for uploaded files."}), 400
        uploads = request.files.getlist("images")
        if any(not file.filename for file in uploads):
            return jsonify({"error": "Select a valid file for every image"}), 400
        try:
            payload = parse_border_payload(request.form, len(uploads))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if payload.sourceIds is None and not uploads:
            return jsonify({"error": "No file uploaded"}), 400
        try:
            job = runtime.job_submission.submit_border(
                payload,
                uploads,
                preview_workspace_id(),
            )
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except (ImageIntakeInvalid, ImageIntakeTooLarge) as exc:
            return intake_error(exc)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(serialize_job(job)), 202

    @jobs.get("/api/jobs/<job_id>")
    def job_status(job_id: str):
        try:
            job = runtime.job_results.status(job_id)
            payload = serialize_job(job, runtime.job_results)
        except JobNotFound:
            return jsonify({"error": "Job not found"}), 404
        except JobArtifactsExpired:
            return jsonify({"error": _EXPIRED_ARTIFACTS_MESSAGE}), 410
        return jsonify(payload)

    @jobs.get("/download/<job_id>/<filename>")
    def download_file(job_id: str, filename: str):
        try:
            job = runtime.job_results.for_download(job_id)
            if job is None:
                return redirect(url_for("pages.home"))
            artifact = runtime.job_results.artifact_path(job, filename, role="output")
        except JobArtifactsExpired:
            return jsonify({"error": _EXPIRED_ARTIFACTS_MESSAGE}), 410
        if artifact is None:
            return jsonify({"error": "Result not found"}), 404
        try:
            return send_file(artifact, as_attachment=True)
        except FileNotFoundError:
            return jsonify({"error": _EXPIRED_ARTIFACTS_MESSAGE}), 410

    @jobs.get("/download-all/<job_id>")
    def download_all_files(job_id: str):
        try:
            job = runtime.job_results.for_download(job_id)
        except JobArtifactsExpired:
            return jsonify({"error": _EXPIRED_ARTIFACTS_MESSAGE}), 410
        if job is None:
            return redirect(url_for("pages.home"))
        if job.get("status") != "succeeded" or not job.get("outputs", []):
            return redirect(url_for("pages.results_page", job_id=job_id))
        try:
            archive = runtime.job_results.archive(job_id, job)
        except JobArtifactsExpired:
            return jsonify({"error": _EXPIRED_ARTIFACTS_MESSAGE}), 410
        try:
            archive.seek(0, 2)
            archive_size = archive.tell()
            archive.seek(0)
            response = send_file(
                archive,
                mimetype="application/zip",
                as_attachment=True,
                download_name=f"processed_images_{job_id}.zip",
                conditional=False,
            )
            response.content_length = archive_size
            response.make_conditional(
                request.environ,
                accept_ranges=True,
                complete_length=archive_size,
            )
        except BaseException:
            archive.close()
            raise
        response.call_on_close(archive.close)
        return response

    return jobs
