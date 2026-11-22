"""Legacy form and JSON palette export routes."""

from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from PIL import Image, UnidentifiedImageError

from routers.presenters import serialize_job
from routers.workspace import preview_workspace_id
from services.preview_source_store import PreviewSourceNotFound


def create_palette_blueprint(runtime):
    palette = Blueprint("palette", __name__)

    @palette.post("/palette")
    def palette_form():
        num_colors = request.form.get("num_colors", "")

        def form_error(message):
            return render_template(
                "palette_validation.html",
                error=message,
                num_colors=num_colors,
            ), 400

        try:
            num_colors = int(num_colors)
        except ValueError:
            return form_error("Choose a whole number of colors between 1 and 32.")
        if not 1 <= num_colors <= 32:
            return form_error("Choose a whole number of colors between 1 and 32.")
        image = request.files.get("image")
        if not image or not image.filename:
            return form_error("Please select an image.")
        try:
            job = runtime.palette_exports.legacy_upload(image, num_colors)
        except (
            UnidentifiedImageError,
            OSError,
            ValueError,
            Image.DecompressionBombError,
        ):
            return form_error(
                "Unable to read this image. Please upload a valid, supported image file."
            )
        return redirect(url_for("pages.results_page", job_id=job["id"]))

    @palette.post("/api/palette")
    def palette_api():
        image = request.files.get("image")
        source_id = request.form.get("source_id")
        if source_id and image and image.filename:
            return jsonify({
                "error": "Provide either an uploaded image or a staged source, not both."
            }), 400
        if not source_id and (not image or not image.filename):
            return jsonify({"error": "Please select an image."}), 400
        try:
            raw_count = request.form.get("num_colors", "7")
            count = int(raw_count)
            if str(raw_count).strip() != str(count) or not 1 <= count <= 32:
                raise ValueError("Choose a whole number of colors between 1 and 32.")
            client_id = request.form.get("clientImageId") or None
            if client_id is not None and len(client_id) > 128:
                raise ValueError("clientImageId must be 128 characters or fewer")
        except (TypeError, ValueError) as exc:
            message = str(exc) or "Choose a whole number of colors between 1 and 32."
            return jsonify({"error": message}), 400

        try:
            job = runtime.palette_exports.api_export(
                image=image,
                source_id=source_id,
                workspace_id=preview_workspace_id(),
                count=count,
                client_id=client_id,
            )
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except (
            UnidentifiedImageError,
            OSError,
            ValueError,
            Image.DecompressionBombError,
        ):
            return jsonify({
                "error": "Unable to read this image. Please upload a valid, supported image file."
            }), 400
        return jsonify(serialize_job(job)), 200

    return palette
