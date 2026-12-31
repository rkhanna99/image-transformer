"""Legacy form and JSON palette export routes."""

import logging

from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from PIL import Image, UnidentifiedImageError

from routers.presenters import serialize_job
from routers.workspace import preview_workspace_id
from services.image_intake import ImageIntakeInvalid, ImageIntakeTooLarge, inspect_image
from services.job_errors import SAFE_IMAGE_ERROR, SAFE_JOB_ERROR
from services.preview_source_store import PreviewSourceNotFound


logger = logging.getLogger("image_transformer.app")


def create_palette_blueprint(runtime):
    palette = Blueprint("palette", __name__)

    @palette.post("/palette")
    def palette_form():
        num_colors = request.form.get("num_colors", "")

        def form_error(message, status=400):
            return render_template(
                "palette_validation.html",
                error=message,
                num_colors=num_colors,
            ), status

        try:
            num_colors = int(num_colors)
        except ValueError:
            return form_error("Choose a whole number of colors between 1 and 32.")
        if not 1 <= num_colors <= 32:
            return form_error("Choose a whole number of colors between 1 and 32.")
        image_parts = request.files.getlist("image")
        if any(name != "image" for name in request.files.keys()) or len(image_parts) > 1:
            return form_error("Please select one image file.")
        image = image_parts[0] if image_parts else None
        if not image or not image.filename:
            return form_error("Please select an image.")
        try:
            inspect_image(
                image.stream,
                image.filename,
                max_bytes=runtime.preview_source_store.max_source_bytes,
                max_pixels=runtime.preview_source_store.max_source_pixels,
            )
        except ImageIntakeTooLarge as exc:
            return form_error(str(exc), status=413)
        except ImageIntakeInvalid:
            return form_error(SAFE_IMAGE_ERROR)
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
        except Exception as exc:
            logger.error(
                "Palette export failed event=palette_export_failed error_class=%s",
                type(exc).__name__,
            )
            return form_error(SAFE_JOB_ERROR, status=500)
        return redirect(url_for("pages.results_page", job_id=job["id"]))

    @palette.post("/api/palette")
    def palette_api():
        image_parts = request.files.getlist("image")
        if any(name != "image" for name in request.files.keys()) or len(image_parts) > 1:
            return jsonify({"error": "Provide one image file for this request."}), 400
        image = image_parts[0] if image_parts else None
        source_id = request.form.get("source_id")
        if image is not None and not image.filename:
            return jsonify({"error": "Please select an image."}), 400
        if source_id and image and image.filename:
            return jsonify({
                "error": "Provide either an uploaded image or a staged source, not both."
            }), 400
        if not source_id and (not image or not image.filename):
            return jsonify({"error": "Please select an image."}), 400
        try:
            raw_count = request.form.get("num_colors", "7")
            count = int(raw_count)
        except (TypeError, ValueError):
            return jsonify({
                "error": "Choose a whole number of colors between 1 and 32."
            }), 400
        if str(raw_count).strip() != str(count) or not 1 <= count <= 32:
            return jsonify({
                "error": "Choose a whole number of colors between 1 and 32."
            }), 400
        client_id = request.form.get("clientImageId") or None
        if client_id is not None and len(client_id) > 128:
            return jsonify({"error": "clientImageId must be 128 characters or fewer"}), 400

        if image and image.filename:
            try:
                inspect_image(
                    image.stream,
                    image.filename,
                    max_bytes=runtime.preview_source_store.max_source_bytes,
                    max_pixels=runtime.preview_source_store.max_source_pixels,
                )
            except ImageIntakeTooLarge as exc:
                return jsonify({"error": str(exc)}), 413
            except ImageIntakeInvalid:
                return jsonify({"error": SAFE_IMAGE_ERROR}), 400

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
        except Exception as exc:
            logger.error(
                "Palette export failed event=palette_export_failed error_class=%s",
                type(exc).__name__,
            )
            return jsonify({"error": SAFE_JOB_ERROR}), 500
        return jsonify(serialize_job(job)), 200

    return palette
