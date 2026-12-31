"""HTTP route for committed address lookup."""

import logging
import math

from flask import Blueprint, jsonify, request

from services.job_errors import location_error_message


logger = logging.getLogger("image_transformer.app")


def create_location_blueprint(runtime):
    location = Blueprint("location", __name__)

    @location.post("/api/location/resolve")
    def resolve_location():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Location request must be a JSON object."}), 400
        address = payload.get("address")
        if not isinstance(address, str) or len(address) > 1000:
            return jsonify({"error": "Address must be text with 1000 characters or fewer."}), 400
        normalized = " ".join(address.split())
        if not normalized:
            return jsonify({"error": "Enter an address or a complete latitude and longitude pair."}), 400
        try:
            latitude, longitude = runtime.location_lookup(normalized.casefold())
            if not math.isfinite(latitude) or not -90 <= latitude <= 90:
                raise ValueError("The address returned an invalid latitude.")
            if not math.isfinite(longitude) or not -180 <= longitude <= 180:
                raise ValueError("The address returned an invalid longitude.")
            return jsonify({"latitude": latitude, "longitude": longitude})
        except ValueError as exc:
            return jsonify({"error": location_error_message(exc)}), 400
        except Exception as exc:
            logger.error(
                "Address lookup failed event=location_lookup_failed error_class=%s",
                type(exc).__name__,
            )
            return jsonify({
                "error": "Could not look up this address. Check your connection and try again."
            }), 502

    return location
