"""Safe HTTP error translation shared by isolated FastAPI routers."""

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.schemas.common import ApiError
from services.image_intake import ImageIntakeInvalid, ImageIntakeTooLarge
from services.job_results import JobArtifactsExpired, JobNotFound
from services.previews import PreviewBusy
from services.preview_source_store import (
    PreviewSourceCapacity,
    PreviewSourceInvalid,
    PreviewSourceNotFound,
    PreviewSourceTooLarge,
)
from services.qr_generation import QrReferenceTooLarge


_INTERNAL_ERROR = "Internal server error."
_STATUS_MESSAGES = {
    400: "Invalid request.",
    404: "Not found.",
    410: "These job files are no longer available. Upload the original and generate again.",
    413: "Request exceeds a configured size limit.",
    429: "Service is busy. Try again shortly.",
    500: _INTERNAL_ERROR,
    502: "An upstream service could not complete the request.",
}
_HTML_VALIDATION_BODY = (
    "<!doctype html><html><head><title>Bad Request</title></head>"
    "<body><h1>Bad Request</h1><p>The request could not be understood.</p></body></html>"
)
_LEGACY_HTML_VALIDATION_ROUTES = {("POST", "/palette")}
_SAFE_EXCEPTION_HEADERS = {"allow", "retry-after", "www-authenticate"}


def _error(status_code: int, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    # Validate the body through the same strict public schema used by routes.
    body = ApiError(error=message).model_dump(mode="json")
    return JSONResponse(body, status_code=status_code, headers=headers)


def _status_message(status_code: int) -> str:
    return _STATUS_MESSAGES.get(status_code, "Request could not be completed.")


def _is_legacy_html_request(request: Request) -> bool:
    return (request.method.upper(), request.url.path) in _LEGACY_HTML_VALIDATION_ROUTES


async def _request_validation_error(
    request: Request,
    _exception: RequestValidationError,
) -> JSONResponse | HTMLResponse:
    if _is_legacy_html_request(request):
        return HTMLResponse(_HTML_VALIDATION_BODY, status_code=400)
    return _error(400, _status_message(400))


async def _http_error(request: Request, exception: StarletteHTTPException) -> JSONResponse:
    del request
    # HTTPException.detail is not trusted: routes can accidentally include an
    # input value or internal path. Preserve only status and response headers.
    message = _status_message(exception.status_code)
    headers = {
        name: value
        for name, value in (exception.headers or {}).items()
        if name.lower() in _SAFE_EXCEPTION_HEADERS
    }
    return _error(exception.status_code, message, headers=headers or None)


async def _response_validation_error(
    _request: Request,
    _exception: ResponseValidationError,
) -> JSONResponse:
    return _error(500, _INTERNAL_ERROR)


async def _unexpected_error(_request: Request, _exception: Exception) -> JSONResponse:
    return _error(500, _INTERNAL_ERROR)


def _domain_handler(status_code: int, message: str, *, retry_after: str | None = None) -> Callable:
    async def handle(_request: Request, _exception: Exception) -> JSONResponse:
        headers = {"Retry-After": retry_after} if retry_after is not None else None
        return _error(status_code, message, headers=headers)

    return handle


def install_error_handlers(app: FastAPI) -> None:
    """Register one safe translator set without adding or enabling routes."""

    app.add_exception_handler(RequestValidationError, _request_validation_error)
    app.add_exception_handler(ResponseValidationError, _response_validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(JobNotFound, _domain_handler(404, "Job not found"))
    app.add_exception_handler(
        JobArtifactsExpired,
        _domain_handler(410, _STATUS_MESSAGES[410]),
    )
    app.add_exception_handler(
        PreviewSourceNotFound,
        _domain_handler(404, "Preview source not found."),
    )
    for exception_type in (PreviewSourceInvalid, ImageIntakeInvalid):
        app.add_exception_handler(
            exception_type,
            _domain_handler(400, _STATUS_MESSAGES[400]),
        )
    for exception_type in (PreviewSourceTooLarge, ImageIntakeTooLarge, QrReferenceTooLarge):
        app.add_exception_handler(
            exception_type,
            _domain_handler(413, _STATUS_MESSAGES[413]),
        )
    for exception_type in (PreviewSourceCapacity, PreviewBusy):
        app.add_exception_handler(
            exception_type,
            _domain_handler(429, _STATUS_MESSAGES[429], retry_after="1"),
        )
    app.add_exception_handler(Exception, _unexpected_error)
