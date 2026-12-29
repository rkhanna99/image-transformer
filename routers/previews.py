"""Temporary image source and live preview routes."""

from datetime import datetime, timezone
import logging
import math

from flask import Blueprint, jsonify, request, send_file, url_for
from PIL import Image, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge

from processing_scripts.metadata_renderers import MetadataRenderOptions
from routers.workspace import preview_workspace_id
from services.preview_source_store import (
    PreviewSourceCapacity,
    PreviewSourceInvalid,
    PreviewSourceNotFound,
    PreviewSourceTooLarge,
)
from services.previews import PreviewBusy
from models.commands import validate_ratio


logger = logging.getLogger("image_transformer.app")


def _busy_response(message: str):
    response = jsonify({"error": message})
    response.status_code = 429
    response.headers["Retry-After"] = "1"
    return response


def create_previews_blueprint(runtime):
    previews = Blueprint("previews", __name__)

    @previews.post("/api/preview-sources")
    def register_preview_source():
        source_store = runtime.preview_source_store
        route_limit = source_store.max_source_bytes + 128 * 1024
        request.max_content_length = min(request.max_content_length or route_limit, route_limit)
        limit_error = (
            {"error": "The uploaded request is too large. Reduce its size and try again."}
            if request.max_content_length < route_limit
            else {
                "error": (
                    "Preview source images must be "
                    f"{max(1, source_store.max_source_bytes // (1024 * 1024))} MB or smaller."
                )
            }
        )
        try:
            if any(name != "image" for name in request.files.keys()):
                return jsonify({"error": "Use the image field for the uploaded file."}), 400
            image_parts = request.files.getlist("image")
            if len(image_parts) > 1:
                return jsonify({"error": "Provide one image file for this request."}), 400
            image = image_parts[0] if image_parts else None
        except RequestEntityTooLarge:
            return jsonify(limit_error), 413
        if image is None or not image.filename:
            return jsonify({"error": "Please select an image."}), 400
        try:
            source = source_store.register(
                image.stream,
                image.filename,
                preview_workspace_id(),
            )
        except PreviewSourceTooLarge as exc:
            return jsonify({"error": str(exc)}), 413
        except PreviewSourceCapacity as exc:
            return _busy_response(str(exc))
        except PreviewSourceInvalid as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({
            "source_id": source.source_id,
            "original_filename": source.original_filename,
            "byte_size": source.byte_size,
            "sha256": source.sha256,
            "width": source.width,
            "height": source.height,
            "format": source.image_format,
            "expires_at": datetime.fromtimestamp(
                source.expires_at,
                timezone.utc,
            ).isoformat(),
            "display_url": url_for(
                "previews.preview_source_display",
                source_id=source.source_id,
            ),
        }), 201

    @previews.get("/api/preview-sources/<source_id>/display")
    def preview_source_display(source_id: str):
        try:
            with runtime.preview_service.lease(
                source_id,
                preview_workspace_id(),
            ) as source:
                display_path = runtime.preview_service.display_path(source)
                response = send_file(
                    display_path,
                    mimetype="image/png",
                    max_age=0,
                    conditional=False,
                )
                response.headers["Cache-Control"] = "private, no-store"
                response.headers["X-Content-Type-Options"] = "nosniff"
                return response
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except PreviewSourceCapacity as exc:
            return _busy_response(str(exc))
        except (OSError, UnidentifiedImageError) as exc:
            logger.warning(
                "Preview display failed event=preview_display_failed error_class=%s",
                type(exc).__name__,
            )
            return jsonify({"error": "Unable to decode this image for preview."}), 400
        except Exception as exc:
            logger.error(
                "Preview display failed event=preview_display_failed error_class=%s",
                type(exc).__name__,
            )
            return jsonify({"error": "Unable to render this image preview."}), 500

    @previews.delete("/api/preview-sources/<source_id>")
    def release_preview_source(source_id: str):
        if not runtime.preview_source_store.release(
            source_id,
            preview_workspace_id(),
        ):
            return jsonify({"error": "Preview source not found."}), 404
        return "", 204

    @previews.post("/api/previews/metadata")
    def metadata_preview():
        route_limit = 64 * 1024
        request.max_content_length = min(request.max_content_length or route_limit, route_limit)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Preview request must be a JSON object."}), 400
        source_id = payload.get("source_id")
        revision = payload.get("revision", "")
        settings = payload.get("settings", {})
        if not isinstance(source_id, str) or not isinstance(settings, dict):
            return jsonify({
                "error": "A preview source and settings object are required."
            }), 400
        if not isinstance(revision, (str, int)) or len(str(revision)) > 128:
            return jsonify({"error": "Preview revision is invalid."}), 400

        try:
            title = settings.get("photoName", "")
            address = settings.get("address", "")
            if not isinstance(title, str) or len(title) > 500:
                raise ValueError("Photo title must be 500 characters or fewer.")
            if not isinstance(address, str) or len(address) > 1000:
                raise ValueError("Address must be 1000 characters or fewer.")
            options = MetadataRenderOptions.from_mapping(settings)
            normalized_ratio = validate_ratio(
                settings.get("aspectRatio", "Default"),
                settings.get("customAspectRatio"),
            )
            ratio = None if normalized_ratio == "Default" else tuple(
                int(value) for value in normalized_ratio.split(":")
            )
            latitude_text = settings.get("latitude", "")
            longitude_text = settings.get("longitude", "")
            if not isinstance(latitude_text, str) or not isinstance(longitude_text, str):
                raise ValueError("Coordinates must be text.")
            coordinates = None
            if latitude_text.strip() and longitude_text.strip():
                latitude, longitude = float(latitude_text), float(longitude_text)
                if not math.isfinite(latitude) or not -90 <= latitude <= 90:
                    raise ValueError("Latitude must be between -90 and 90.")
                if not math.isfinite(longitude) or not -180 <= longitude <= 180:
                    raise ValueError("Longitude must be between -180 and 180.")
                coordinates = latitude, longitude
        except (TypeError, ValueError, OverflowError) as exc:
            return jsonify({"error": str(exc)}), 400

        try:
            with runtime.preview_service.lease(
                source_id,
                preview_workspace_id(),
            ) as source:
                output = runtime.preview_service.metadata_preview(
                    source,
                    title=title,
                    address=address,
                    options=options,
                    ratio=ratio,
                    coordinates=coordinates,
                )
                response = send_file(
                    output,
                    mimetype="image/jpeg",
                    download_name="metadata-preview.jpg",
                    max_age=0,
                    conditional=False,
                )
                response.headers["Cache-Control"] = "private, no-store"
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["X-Preview-Revision"] = str(revision)
                response.headers["X-Preview-Source"] = source.source_id
                return response
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except PreviewSourceCapacity as exc:
            return _busy_response(str(exc))
        except PreviewBusy as exc:
            return _busy_response(str(exc))
        except (OSError, UnidentifiedImageError, ValueError) as exc:
            logger.warning(
                "Metadata preview failed event=metadata_preview_failed error_class=%s",
                type(exc).__name__,
            )
            return jsonify({"error": "Unable to render this metadata preview."}), 400
        except Exception as exc:
            logger.error(
                "Metadata preview failed event=metadata_preview_failed error_class=%s",
                type(exc).__name__,
            )
            return jsonify({"error": "Unable to render this metadata preview."}), 500

    @previews.post("/api/previews/palette")
    def palette_preview():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Preview payload must be a JSON object."}), 400
        source_id = payload.get("source_id")
        count = payload.get("count")
        if not isinstance(source_id, str):
            return jsonify({"error": "A preview source is required."}), 400
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 32:
            return jsonify({
                "error": "Choose a whole number of colors between 1 and 32."
            }), 400
        try:
            with runtime.preview_service.lease(
                source_id,
                preview_workspace_id(),
            ) as source:
                colors = runtime.preview_service.palette_preview(source, count)
                return jsonify({
                    "source_id": source_id,
                    "count": count,
                    "palette": colors,
                })
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except PreviewBusy as exc:
            return _busy_response(str(exc))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    return previews
