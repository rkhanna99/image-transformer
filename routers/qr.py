"""QR code creation route."""

from flask import Blueprint, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from routers.workspace import preview_workspace_id
from services.preview_source_store import PreviewSourceNotFound
from services.previews import PreviewBusy
from services.qr_generation import QrReferenceTooLarge
from services.qr_code_service import MAX_REFERENCE_BYTES


def create_qr_blueprint(runtime):
    qr = Blueprint("qr", __name__)

    @qr.post("/api/qr-code")
    def qr_code():
        request.max_content_length = MAX_REFERENCE_BYTES + 128 * 1024
        if (
            request.content_length is not None
            and request.content_length > MAX_REFERENCE_BYTES + 128 * 1024
        ):
            return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413
        try:
            reference_image = request.files.get("reference_image")
            form = request.form
        except RequestEntityTooLarge:
            return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413
        if reference_image and not reference_image.filename:
            reference_image = None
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
