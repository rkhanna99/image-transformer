"""Framework-neutral request and response cases for the public HTTP surface.

The route table mirrors the audited Flask decorators. Payload helpers use
synthetic image bytes and stable semantic fields so adapters for other factories
can replay the same examples.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import json
from typing import Any, Protocol

from PIL import Image


@dataclass(frozen=True)
class FilePart:
    name: str
    filename: str
    content: bytes
    content_type: str = "image/png"


@dataclass(frozen=True)
class FormPart:
    name: str
    value: str


@dataclass(frozen=True)
class ContractResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any | None:
        try:
            return json.loads(self.body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


class ContractSession(Protocol):
    def request(self, method: str, path: str, **kwargs: Any) -> ContractResponse:
        ...


class ContractHarness(Protocol):
    session: ContractSession

    def new_session(self) -> ContractSession:
        ...

    def registered_route_pairs(self) -> set[tuple[str, str]]:
        ...

    def remove_ui_shell(self) -> None:
        ...

    def expire_artifacts(self, job_id: str) -> None:
        ...

    def remove_preview_fields(self, job_id: str) -> None:
        ...

    def create_empty_succeeded_job(self) -> str:
        ...

    def metadata_preview_busy(self):
        ...

    def close(self) -> None:
        ...


@dataclass(frozen=True)
class RouteCase:
    method: str
    path: str
    success_status: int
    intent: str = "positive"


ROUTE_CASES = (
    RouteCase("POST", "/process-image", 202),
    RouteCase("POST", "/process-images", 202),
    RouteCase("POST", "/white-border", 202),
    RouteCase("GET", "/api/jobs/<job_id>", 200),
    RouteCase("GET", "/download/<job_id>/<filename>", 200),
    RouteCase("GET", "/download-all/<job_id>", 200),
    RouteCase("POST", "/api/location/resolve", 200),
    RouteCase("GET", "/", 200),
    RouteCase("GET", "/healthz", 200),
    RouteCase("GET", "/static/uploads/jobs/<job_id>/<path:filename>", 200),
    RouteCase("GET", "/metadata", 200),
    RouteCase("GET", "/border", 200),
    RouteCase("GET", "/palette", 200),
    RouteCase("GET", "/qr-code", 200),
    RouteCase("GET", "/results", 302),
    RouteCase("GET", "/results/<job_id>", 200),
    RouteCase("GET", "/__test__/preview-metrics", 404, "intentional default denial"),
    RouteCase("POST", "/palette", 302),
    RouteCase("POST", "/api/palette", 200),
    RouteCase("POST", "/api/preview-sources", 201),
    RouteCase("GET", "/api/preview-sources/<source_id>/display", 200),
    RouteCase("DELETE", "/api/preview-sources/<source_id>", 204),
    RouteCase("POST", "/api/previews/metadata", 200),
    RouteCase("POST", "/api/previews/palette", 200),
    RouteCase("POST", "/api/qr-code", 200),
)

GET_ROUTE_CASES = tuple(case for case in ROUTE_CASES if case.method == "GET")
KNOWN_BASELINE_DELTAS = (
    (
        "POST",
        "/api/qr-code",
        400,
        "The current uploaded-reference byte-limit failure is 400; the corrected ledger requires 413.",
    ),
    (
        "GET",
        "/static/uploads/jobs/<job_id>/<path:filename>/",
        200,
        "The current Flask path converter accepts a trailing separator; LUNA-06 records the safe-basename correction.",
    ),
)
STATIC_UI_FILES = (
    ("/static/ui/favicon.png", "image/png"),
    ("/static/ui/assets/entry.js", "text/javascript"),
    ("/static/ui/assets/lazy.js", "text/javascript"),
)
TRAILING_SLASH_CASES = tuple(
    (case.method, case.path + "/")
    for case in ROUTE_CASES
    if case.path != "/"
)


@dataclass(frozen=True)
class NegativeCase:
    name: str
    method: str
    path: str
    expected_status: int
    request_kind: str


NEGATIVE_CASES = (
    NegativeCase("metadata invalid payload", "POST", "/process-image", 400, "bad_metadata"),
    NegativeCase("metadata batch invalid index", "POST", "/process-images", 400, "bad_batch_index"),
    NegativeCase("border invalid size", "POST", "/white-border", 400, "bad_border"),
    NegativeCase("unknown saved job", "GET", "/api/jobs/<job_id>", 404, "unknown_job"),
    NegativeCase("unknown file download redirects home", "GET", "/download/<job_id>/<filename>", 302, "unknown_download"),
    NegativeCase("unknown archive redirects home", "GET", "/download-all/<job_id>", 302, "unknown_archive"),
    NegativeCase("expired saved job", "GET", "/api/jobs/<job_id>", 410, "expired_status"),
    NegativeCase("expired file download", "GET", "/download/<job_id>/<filename>", 410, "expired_download"),
    NegativeCase("expired archive download", "GET", "/download-all/<job_id>", 410, "expired_archive"),
    NegativeCase("location malformed input", "POST", "/api/location/resolve", 400, "bad_location"),
    NegativeCase("location provider failure", "POST", "/api/location/resolve", 502, "failed_location"),
    NegativeCase("default metrics denied", "GET", "/__test__/preview-metrics", 404, "metrics_disabled"),
    NegativeCase("legacy palette escaped form error", "POST", "/palette", 400, "bad_legacy_palette"),
    NegativeCase("palette API missing image", "POST", "/api/palette", 400, "missing_palette_image"),
    NegativeCase("preview source missing image", "POST", "/api/preview-sources", 400, "missing_source_image"),
    NegativeCase("preview source over limit", "POST", "/api/preview-sources", 413, "large_source_image"),
    NegativeCase("QR file byte limit baseline response", "POST", "/api/qr-code", 400, "large_qr_file"),
    NegativeCase("QR aggregate request limit", "POST", "/api/qr-code", 413, "large_qr_request"),
    NegativeCase("foreign staged display", "GET", "/api/preview-sources/<source_id>/display", 404, "foreign_display"),
    NegativeCase("foreign staged release", "DELETE", "/api/preview-sources/<source_id>", 404, "foreign_release"),
    NegativeCase("missing metadata preview source", "POST", "/api/previews/metadata", 404, "missing_metadata_source"),
    NegativeCase("busy metadata preview", "POST", "/api/previews/metadata", 429, "busy_metadata_preview"),
    NegativeCase("invalid palette preview count", "POST", "/api/previews/palette", 400, "bad_palette_preview"),
    NegativeCase("missing QR destination", "POST", "/api/qr-code", 400, "missing_qr_url"),
)


def png_bytes(
    color: tuple[int, int, int] = (40, 120, 200),
    *,
    size: tuple[int, int] = (32, 20),
    patterned: bool = False,
) -> bytes:
    image = Image.new("RGB", size, color)
    if patterned:
        for y in range(size[1]):
            for x in range(size[0]):
                image.putpixel(
                    (x, y),
                    ((x * 37 + y * 13) % 256, (x * 11 + y * 47) % 256, (x * 53 + y * 7) % 256),
                )
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def palette_export_parts() -> list[FormPart | FilePart]:
    return [
        FormPart("num_colors", "2"),
        FilePart("image", "synthetic-palette.png", png_bytes((45, 170, 95))),
    ]


def metadata_settings(client_id: str, *, title: str = "") -> dict[str, Any]:
    return {
        "latitude": "0",
        "longitude": "0",
        "photoName": title,
        "clientImageId": client_id,
        "showGpsCoordinates": False,
        "showColorStrip": False,
    }


def single_metadata_parts() -> list[FormPart | FilePart]:
    return [
        FormPart("payload", json.dumps(metadata_settings("single-order"))),
        FilePart("image", "synthetic-single.png", png_bytes((190, 70, 30))),
    ]


def batch_metadata_parts() -> list[FormPart | FilePart]:
    payload = {
        "images": [
            {"fileIndex": 1, **metadata_settings("blue-first", title="Blue first")},
            {"fileIndex": 0, **metadata_settings("red-second", title="Red second")},
        ]
    }
    return [
        FilePart("images", "synthetic-red.png", png_bytes((230, 25, 35))),
        FilePart("images", "synthetic-blue.png", png_bytes((30, 40, 230))),
        FormPart("payload", json.dumps(payload)),
    ]


def border_parts() -> list[FormPart | FilePart]:
    return [
        FilePart("images", "synthetic-left.png", png_bytes((210, 30, 40))),
        FilePart("images", "synthetic-right.png", png_bytes((30, 50, 210))),
        FormPart(
            "payload",
            json.dumps({"clientImageIds": ["border-left", "border-right"], "borderSize": 5}),
        ),
    ]


def invalid_metadata_parts() -> list[FormPart | FilePart]:
    return [
        FormPart("payload", "{"),
        FilePart("image", "synthetic-bad.png", png_bytes()),
    ]


def invalid_batch_index_parts() -> list[FormPart | FilePart]:
    payload = {"images": [{"fileIndex": 1, **metadata_settings("out-of-range")}]}
    return [
        FilePart("images", "synthetic-only.png", png_bytes()),
        FormPart("payload", json.dumps(payload)),
    ]


def invalid_border_parts() -> list[FormPart | FilePart]:
    return [
        FormPart("payload", json.dumps({"borderSize": 99})),
        FilePart("images", "synthetic-border.png", png_bytes()),
    ]


def job_route_path(route_template: str, *, job_id: str, filename: str | None = None) -> str:
    path = route_template.replace("<job_id>", job_id)
    if filename is not None:
        path = path.replace("<filename>", filename)
        path = path.replace("<path:filename>", filename)
    return path


def source_route_path(route_template: str, *, source_id: str) -> str:
    return route_template.replace("<source_id>", source_id)


def json_error_shape(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"error"} and isinstance(value["error"], str)
