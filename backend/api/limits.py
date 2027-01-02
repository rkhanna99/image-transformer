"""ASGI request-byte and multipart-part budgets."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Mapping

from services.preview_source_store import DEFAULT_MAX_SOURCE_BYTES
from services.qr_code_service import MAX_REFERENCE_BYTES


MIB = 1024 * 1024
DEFAULT_AGGREGATE_BYTES = 256 * MIB
DEFAULT_JSON_BYTES = 64 * 1024
MULTIPART_OVERHEAD_BYTES = 128 * 1024
DEFAULT_QR_BYTES = MAX_REFERENCE_BYTES + MULTIPART_OVERHEAD_BYTES
DEFAULT_STAGING_BYTES = DEFAULT_MAX_SOURCE_BYTES + MULTIPART_OVERHEAD_BYTES
DEFAULT_MAX_FORM_PARTS = 128
DEFAULT_MAX_FORM_FILES = DEFAULT_MAX_FORM_PARTS
DEFAULT_MAX_FORM_FIELDS = DEFAULT_MAX_FORM_PARTS
DEFAULT_MAX_FORM_PART_BYTES = 1024 * 1024

REQUEST_TOO_LARGE_MESSAGE = "The uploaded request is too large. Reduce its size and try again."
QR_TOO_LARGE_MESSAGE = "Reference images must be 10 MB or smaller."
STAGING_TOO_LARGE_MESSAGE = (
    f"Preview source images must be {max(1, DEFAULT_MAX_SOURCE_BYTES // MIB)} MB or smaller."
)


@dataclass(frozen=True)
class BodyLimit:
    """One byte budget and its safe public error text."""

    max_bytes: int
    message: str = REQUEST_TOO_LARGE_MESSAGE

    def __post_init__(self) -> None:
        if type(self.max_bytes) is not int or self.max_bytes < 0:
            raise ValueError("Body limits must be non-negative integers")
        if not isinstance(self.message, str) or not self.message:
            raise ValueError("A body limit needs a safe error message")


DEFAULT_ROUTE_LIMITS = {
    ("POST", "/api/preview-sources"): BodyLimit(
        DEFAULT_STAGING_BYTES,
        STAGING_TOO_LARGE_MESSAGE,
    ),
    ("POST", "/api/previews/metadata"): BodyLimit(DEFAULT_JSON_BYTES),
    ("POST", "/api/qr-code"): BodyLimit(
        DEFAULT_QR_BYTES,
        QR_TOO_LARGE_MESSAGE,
    ),
}


@dataclass(frozen=True)
class BodyLimits:
    """Global, JSON and exact-route request limits for one ASGI application."""

    aggregate: BodyLimit = BodyLimit(DEFAULT_AGGREGATE_BYTES)
    json: BodyLimit = BodyLimit(DEFAULT_JSON_BYTES)
    route_limits: Mapping[tuple[str, str], BodyLimit] = field(
        default_factory=lambda: dict(DEFAULT_ROUTE_LIMITS)
    )

    def __post_init__(self) -> None:
        if not isinstance(self.aggregate, BodyLimit) or not isinstance(self.json, BodyLimit):
            raise TypeError("Aggregate and JSON limits must be BodyLimit values")
        normalized = {}
        for key, limit in self.route_limits.items():
            if (
                not isinstance(key, tuple)
                or len(key) != 2
                or not isinstance(key[0], str)
                or not isinstance(key[1], str)
                or not isinstance(limit, BodyLimit)
            ):
                raise TypeError("Route limits must map (method, path) pairs to BodyLimit values")
            normalized[(key[0].upper(), key[1])] = limit
        object.__setattr__(self, "route_limits", normalized)


DEFAULT_BODY_LIMITS = BodyLimits()


class RequestBodyTooLarge(Exception):
    """Raised while the ASGI receive stream crosses its selected byte budget."""


def _is_json_request(scope) -> bool:
    for name, value in scope.get("headers", ()):
        if name.lower() != b"content-type":
            continue
        media_type = value.partition(b";")[0].strip().lower()
        return media_type == b"application/json" or media_type.endswith(b"+json")
    return False


def request_body_limit(scope, limits: BodyLimits = DEFAULT_BODY_LIMITS) -> BodyLimit:
    """Select the smallest configured budget for an ASGI request."""
    selected = limits.aggregate
    route_key = (str(scope.get("method", "")).upper(), str(scope.get("path", "")))
    route_limit = limits.route_limits.get(route_key)
    if route_limit is not None and route_limit.max_bytes < selected.max_bytes:
        selected = route_limit
    if _is_json_request(scope) and limits.json.max_bytes < selected.max_bytes:
        selected = limits.json
    return selected


def _declared_content_length(scope) -> int | None:
    values = [value for name, value in scope.get("headers", ()) if name.lower() == b"content-length"]
    if len(values) != 1:
        return None
    try:
        text = values[0].decode("ascii")
        if not text or not text.isdecimal():
            return None
        return int(text)
    except (UnicodeDecodeError, ValueError):
        return None


async def _send_too_large(send, message: str) -> None:
    body = json.dumps({"error": message}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ],
    })
    await send({"type": "http.response.body", "body": body, "more_body": False})


class BodyLimitMiddleware:
    """Count every ASGI body chunk without buffering or competing with the parser."""

    def __init__(self, app, *, limits: BodyLimits = DEFAULT_BODY_LIMITS):
        self.app = app
        self.limits = limits

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        limit = request_body_limit(scope, self.limits)
        declared = _declared_content_length(scope)
        if declared is not None and declared > limit.max_bytes:
            await _send_too_large(send, limit.message)
            return

        total = 0
        too_large = False
        response_started = False

        async def bounded_receive():
            nonlocal total, too_large
            message = await receive()
            if message.get("type") == "http.request":
                total += len(message.get("body", b""))
                if total > limit.max_bytes:
                    too_large = True
                    raise RequestBodyTooLarge()
            return message

        async def bounded_send(message):
            nonlocal response_started
            # Starlette's outer error handler can try to send a 500 for the
            # receive exception. Suppress that response so this middleware can
            # still return the safe 413 before any response bytes are emitted.
            if too_large:
                return
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, bounded_receive, bounded_send)
        except RequestBodyTooLarge:
            pass
        if too_large and not response_started:
            await _send_too_large(send, limit.message)
