"""Strict scalar aliases shared by public response schemas."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


StrictText = Annotated[str, StringConstraints(strict=True)]
NonEmptyText = Annotated[str, StringConstraints(strict=True, min_length=1)]
PositiveInteger = Annotated[int, Field(strict=True, gt=0)]
RelativeUrl = Annotated[str, StringConstraints(strict=True, min_length=1)]


class ApiError(BaseModel):
    """Stable error body that never includes request or server details."""

    model_config = ConfigDict(extra="forbid", strict=True)

    error: NonEmptyText


_ERROR_DESCRIPTIONS = {
    400: "Invalid request. Request values and validation details are omitted.",
    404: "The requested resource was not found.",
    410: "The requested result is no longer available.",
    413: "The request exceeds a configured limit.",
    429: "The service is temporarily busy. Retry guidance may be included in headers.",
    500: "The server could not complete the request. Internal details are omitted.",
    502: "An upstream service could not complete the request.",
}


def safe_error_response(status_code: int) -> dict[str, object]:
    """Return a reusable FastAPI response declaration for a safe error body."""

    return {
        "model": ApiError,
        "description": _ERROR_DESCRIPTIONS.get(
            status_code, "A safe error response without request or server details."
        ),
    }
