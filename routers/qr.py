"""QR code creation route."""

from flask import Blueprint, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from routers.workspace import preview_workspace_id
from services.image_intake import ImageIntakeTooLarge
from services.preview_source_store import PreviewSourceNotFound
from services.previews import PreviewBusy
from services.qr_generation import QrReferenceTooLarge
from services.qr_code_service import MAX_REFERENCE_BYTES


def create_qr_blueprint(runtime):
    qr = Blueprint("qr", __name__)

    @qr.post("/api/qr-code")
    def qr_code():
        route_limit = MAX_REFERENCE_BYTES + 128 * 1024
        request.max_content_length = min(request.max_content_length or route_limit, route_limit)
        limit_message = (
            "The uploaded request is too large. Reduce its size and try again."
            if request.max_content_length < route_limit
            else "Reference images must be 10 MB or smaller."
        )
        if (
            request.content_length is not None
            and request.content_length > request.max_content_length
        ):
            return jsonify({"error": limit_message}), 413
        try:
            if any(name != "reference_image" for name in request.files.keys()):
                return jsonify({"error": "Use the reference_image field for the uploaded image."}), 400
            image_parts = request.files.getlist("reference_image")
            if len(image_parts) > 1:
                return jsonify({"error": "Provide one reference image for this request."}), 400
            reference_image = image_parts[0] if image_parts else None
            form = request.form
        except RequestEntityTooLarge:
            return jsonify({"error": limit_message}), 413
        if reference_image is not None and not reference_image.filename:
            return jsonify({"error": "Please select a valid reference image."}), 400
        reference_source_id = form.get("reference_source_id")
        if reference_source_id and reference_image:
            return jsonify({
                "error": "Provide either an uploaded reference or a staged source, not both."
            }), 400
        try:
            result = runtime.qr_generation.generate(
                form,
                reference_image,
                reference_source_id,
                preview_workspace_id(),
            )
        except QrReferenceTooLarge:
            return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413
        except ImageIntakeTooLarge as exc:
            if exc.limit_kind == "bytes":
                return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413
            return jsonify({"error": "Reference images must contain 25 megapixels or fewer."}), 400
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404
        except PreviewBusy as exc:
            response = jsonify({"error": str(exc)})
            response.status_code = 429
            response.headers["Retry-After"] = "1"
            return response
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(result)

    return qr
