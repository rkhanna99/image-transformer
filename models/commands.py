from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import re
from typing import Any


_RATIO = re.compile(r"^([1-9][0-9]*):([1-9][0-9]*)$")
_SOURCE_ID = re.compile(r"^[0-9a-f]{32}$")
MAX_METADATA_TITLE_LENGTH = 500
MAX_METADATA_ADDRESS_LENGTH = 1000


@dataclass
class MetadataImagePayload:
    address: str | None = None
    latitude: str | None = None
    longitude: str | None = None
    photoName: str | None = None
    aspectRatio: str = "Default"
    customAspectRatio: str | None = None
    clientImageId: str | None = None
    overlayStyle: str = "original"
    themeTone: str = "linen-light"
    showGpsCoordinates: bool = True
    showColorStrip: bool = True
    sourceId: str | None = None
    fileIndex: int | None = None

    def as_form(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MetadataBatchPayload:
    images: list[MetadataImagePayload]


@dataclass
class BorderJobPayload:
    borderSize: int = 0
    aspectRatio: str = "Default"
    clientImageIds: list[str] | None = None
    sourceIds: list[str | None] | None = None


def _load_payload_json(raw_payload: str | None) -> dict[str, Any] | None:
    if raw_payload is None or raw_payload == "":
        return None
    try:
        payload = json.loads(raw_payload)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Invalid payload JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a JSON object")
    return payload


def _optional_text(value: Any, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    return value.strip() or None


def validate_metadata_text(
    photo_title: Any,
    address: Any,
    *,
    require_strings: bool = False,
) -> tuple[Any, Any]:
    """Apply the shared Metadata title and address type and length limits."""
    fields = (
        (photo_title, "Photo title", MAX_METADATA_TITLE_LENGTH),
        (address, "Address", MAX_METADATA_ADDRESS_LENGTH),
    )
    for value, label, maximum in fields:
        if value is None and not require_strings:
            continue
        if not isinstance(value, str):
            if require_strings:
                raise ValueError(f"{label} must be {maximum} characters or fewer.")
            field_name = "photoName" if label == "Photo title" else "address"
            raise ValueError(f"{field_name} must be text")
        if len(value) > maximum:
            raise ValueError(f"{label} must be {maximum} characters or fewer.")
    return photo_title, address


def _client_id(value: Any) -> str | None:
    result = _optional_text(value, "clientImageId")
    if result is not None and len(result) > 128:
        raise ValueError("clientImageId must be 128 characters or fewer")
    return result


def _source_id(value: Any) -> str | None:
    result = _optional_text(value, "sourceId")
    if result is not None and not _SOURCE_ID.fullmatch(result):
        raise ValueError("sourceId is invalid")
    return result


def _file_index(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("fileIndex must be a non-negative whole number")
    return value


def validate_ratio(value: Any, custom_value: Any = None) -> str:
    if not isinstance(value, str):
        raise ValueError("Aspect ratio must be text")
    value = value.strip()
    if value in {"Default", "DEFAULT"}:
        return "Default"
    if value == "Custom":
        value = _optional_text(custom_value, "customAspectRatio") or ""
    match = _RATIO.fullmatch(value)
    if not match:
        raise ValueError("Aspect ratio must be Default or a positive W:H ratio")
    # Keep Pillow's requested dimensions finite without narrowing ordinary print sizes.
    width, height = (int(part) for part in match.groups())
    if width > 100_000 or height > 100_000:
        raise ValueError("Aspect ratio values must be 100000 or less")
    return f"{width}:{height}"


def _validate_coordinates(latitude: str | None, longitude: str | None) -> None:
    if (latitude is None) != (longitude is None):
        raise ValueError("Enter both latitude and longitude, or leave both blank")
    if latitude is None:
        return
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError) as exc:
        raise ValueError("Latitude and longitude must be numbers") from exc
    if not math.isfinite(lat) or not -90 <= lat <= 90:
        raise ValueError("Latitude must be between -90 and 90")
    if not math.isfinite(lon) or not -180 <= lon <= 180:
        raise ValueError("Longitude must be between -180 and 180")


def _choice(value: Any, name: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{name} must be one of: {', '.join(choices)}")
    return value


def _visibility(value: Any, name: str, legacy: bool) -> bool:
    if type(value) is bool:
        return value
    if legacy and isinstance(value, str) and value in {"true", "false"}:
        return value == "true"
    raise ValueError(f"{name} must be a boolean")


def _legacy_metadata_options(form, index: int | None = None) -> dict:
    options = {}
    for name in ("overlayStyle", "themeTone", "showGpsCoordinates", "showColorStrip"):
        key = name if index is None else f"{name}[{index}]"
        if key in form:
            options[name] = form.get(key)
    return options


def _metadata_image(data: Any, *, legacy: bool = False) -> MetadataImagePayload:
    if not isinstance(data, dict):
        raise ValueError("Each metadata image must be a JSON object")
    validate_metadata_text(data.get("photoName"), data.get("address"))
    payload = MetadataImagePayload(
        address=_optional_text(data.get("address"), "address"),
        latitude=_optional_text(data.get("latitude"), "latitude"),
        longitude=_optional_text(data.get("longitude"), "longitude"),
        photoName=_optional_text(data.get("photoName"), "photoName"),
        aspectRatio=validate_ratio(data.get("aspectRatio", "Default"), data.get("customAspectRatio")),
        customAspectRatio=_optional_text(data.get("customAspectRatio"), "customAspectRatio"),
        clientImageId=_client_id(data.get("clientImageId")),
        overlayStyle=_choice(data.get("overlayStyle", "original"), "overlayStyle", ("original", "card", "overlay", "film")),
        themeTone=_choice(data.get("themeTone", "linen-light"), "themeTone", ("linen-light", "slate-dark")),
        showGpsCoordinates=_visibility(data.get("showGpsCoordinates", True), "showGpsCoordinates", legacy),
        showColorStrip=_visibility(data.get("showColorStrip", True), "showColorStrip", legacy),
        sourceId=_source_id(data.get("sourceId")),
        fileIndex=_file_index(data.get("fileIndex")),
    )
    _validate_coordinates(payload.latitude, payload.longitude)
    if not payload.latitude and not payload.address:
        raise ValueError("Enter an address or a complete latitude and longitude pair")
    if payload.aspectRatio != "Default" and data.get("aspectRatio") == "Custom":
        payload.aspectRatio = "Custom"
        payload.customAspectRatio = validate_ratio(data.get("customAspectRatio"))
    return payload


def parse_single_metadata_payload(form) -> MetadataImagePayload:
    payload = _load_payload_json(form.get("payload"))
    if payload is not None:
        result = _metadata_image(payload)
        if result.fileIndex is not None:
            raise ValueError("fileIndex is only valid in a batch request")
        return result
    return _metadata_image({
        "address": form.get("address"),
        "latitude": form.get("latitude"),
        "longitude": form.get("longitude"),
        "photoName": form.get("photoName"),
        "aspectRatio": form.get("aspectRatio") or "Default",
        "customAspectRatio": form.get("customAspectRatio"),
        **_legacy_metadata_options(form),
    }, legacy=True)


def parse_batch_metadata_payload(form, image_count: int) -> MetadataBatchPayload:
    payload = _load_payload_json(form.get("payload"))
    if payload is not None:
        images = payload.get("images")
        if not isinstance(images, list):
            raise ValueError("Payload images must be a list")
        result = MetadataBatchPayload(images=[_metadata_image(image) for image in images])
    else:
        result = MetadataBatchPayload(images=[
            _metadata_image({
                "address": form.get(f"address[{index}]"),
                "latitude": form.get(f"latitude[{index}]"),
                "longitude": form.get(f"longitude[{index}]"),
                "photoName": form.get(f"photoName[{index}]"),
                "aspectRatio": form.get(f"aspectRatio[{index}]") or "Default",
                "customAspectRatio": form.get(f"customAspectRatio[{index}]"),
                **_legacy_metadata_options(form, index),
            }, legacy=True)
            for index in range(image_count)
        ])
    if payload is None:
        for index, image in enumerate(result.images):
            image.fileIndex = index
    else:
        staged_count = sum(image.sourceId is not None for image in result.images)
        if len(result.images) != staged_count + image_count:
            raise ValueError("Payload image count must match uploaded files and staged sources")
        for index, image in enumerate(result.images):
            if image.sourceId and image.fileIndex is not None:
                raise ValueError("A metadata image must use either sourceId or fileIndex")
            if not image.sourceId and image.fileIndex is None and len(result.images) == image_count:
                image.fileIndex = index
            if not image.sourceId and image.fileIndex is None:
                raise ValueError("Each metadata image needs a sourceId or fileIndex")
    file_indices = [image.fileIndex for image in result.images if image.fileIndex is not None]
    if len(file_indices) != len(set(file_indices)) or set(file_indices) != set(range(image_count)):
        raise ValueError("fileIndex values must match the uploaded files exactly")
    client_ids = [image.clientImageId for image in result.images if image.clientImageId is not None]
    if len(client_ids) != len(set(client_ids)):
        raise ValueError("clientImageId values must be unique within a batch")
    return result


def parse_border_payload(form, image_count: int | None = None) -> BorderJobPayload:
    payload = _load_payload_json(form.get("payload"))
    if payload is None:
        payload = {"borderSize": form.get("borderSize", "0"), "aspectRatio": form.get("aspectRatio") or "Default"}

    border_size = payload.get("borderSize", 0)
    if isinstance(border_size, bool) or not isinstance(border_size, (int, str)):
        raise ValueError("Border size must be a whole number from 0 to 50")
    try:
        text_size = str(border_size).strip()
        if not re.fullmatch(r"[0-9]+", text_size):
            raise ValueError
        parsed_size = int(text_size)
    except (TypeError, ValueError):
        raise ValueError("Border size must be a whole number from 0 to 50") from None
    if not 0 <= parsed_size <= 50:
        raise ValueError("Border size must be a whole number from 0 to 50")

    ratio = validate_ratio(payload.get("aspectRatio", "Default"))
    raw_ids = payload.get("clientImageIds")
    ids = None
    if raw_ids is not None:
        if not isinstance(raw_ids, list) or any(not isinstance(value, str) or not value or len(value) > 128 for value in raw_ids):
            raise ValueError("clientImageIds must be a list of non-empty IDs")
        if len(raw_ids) != len(set(raw_ids)):
            raise ValueError("clientImageIds values must be unique within a batch")
        ids = raw_ids
    raw_sources = payload.get("sourceIds")
    source_ids = None
    if raw_sources is not None:
        if not isinstance(raw_sources, list):
            raise ValueError("sourceIds must be an ordered list")
        source_ids = []
        for value in raw_sources:
            if value is not None and (not isinstance(value, str) or not _SOURCE_ID.fullmatch(value)):
                raise ValueError("sourceIds values must be valid preview source IDs or null")
            source_ids.append(value)
        if not source_ids:
            raise ValueError("At least one image is required")
        if ids is not None and len(ids) != len(source_ids):
            raise ValueError("clientImageIds count must match sourceIds count")
        if image_count is not None and sum(value is None for value in source_ids) != image_count:
            raise ValueError("Uploaded file count must match null sourceIds entries")
    elif image_count is not None and ids is not None and len(ids) != image_count:
        raise ValueError("clientImageIds count must match uploaded image count")
    return BorderJobPayload(
        borderSize=parsed_size,
        aspectRatio=ratio,
        clientImageIds=ids,
        sourceIds=source_ids,
    )
