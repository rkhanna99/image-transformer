"""Shared limits for canvases allocated by Metadata and Border processing."""

from __future__ import annotations

from dataclasses import dataclass
import os


CANVAS_LIMIT_ERROR = (
    "The requested image composition is too large to process. "
    "Reduce its dimensions or use a less extreme aspect ratio."
)

DEFAULT_MAX_CANVAS_EDGE = 16_384
DEFAULT_MAX_CANVAS_PIXELS = 100_000_000


class CanvasLimitError(ValueError):
    """A requested image canvas exceeds a configured safe allocation bound."""


@dataclass(frozen=True)
class CanvasLimits:
    max_edge: int = DEFAULT_MAX_CANVAS_EDGE
    max_pixels: int = DEFAULT_MAX_CANVAS_PIXELS

    def __post_init__(self):
        if type(self.max_edge) is not int or self.max_edge <= 0:
            raise ValueError("Canvas edge limit must be a positive integer")
        if type(self.max_pixels) is not int or self.max_pixels <= 0:
            raise ValueError("Canvas area limit must be a positive integer")


def _environment_limit(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def get_canvas_limits() -> CanvasLimits:
    """Read the process canvas budget so deployments can tune it per worker."""
    return CanvasLimits(
        max_edge=_environment_limit("TOOLKIT_MAX_CANVAS_EDGE", DEFAULT_MAX_CANVAS_EDGE),
        max_pixels=_environment_limit("TOOLKIT_MAX_CANVAS_PIXELS", DEFAULT_MAX_CANVAS_PIXELS),
    )


def checked_size(width: int, height: int, limits: CanvasLimits | None = None) -> tuple[int, int]:
    """Return integer dimensions or raise before an image allocation occurs."""
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise ValueError("Canvas dimensions must be positive integers")
    limits = limits or get_canvas_limits()
    if width > limits.max_edge or height > limits.max_edge or width * height > limits.max_pixels:
        raise CanvasLimitError(CANVAS_LIMIT_ERROR)
    return width, height
