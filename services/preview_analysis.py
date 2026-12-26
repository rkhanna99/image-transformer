"""Cache source metadata and exact palette inputs across preview changes."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Any

from PIL import Image, ImageOps

from processing_scripts.color_palette import (
    extract_colors,
    extract_dominant_palette,
    rgba_analysis_sample,
)
from processing_scripts.helpers import apply_location_to_metadata, get_raw_image_metadata
from services.preview_source_store import PreviewSource, PreviewSourceStore

_ANALYSIS_MAX_EDGE = 256
_PALETTE_VERSION = "deterministic-kmeans-10-v1"


@dataclass
class _SourceAnalysis:
    lock: threading.RLock = field(default_factory=threading.RLock)
    raw_metadata: dict[str, Any] | None = None
    sample: Image.Image | None = None
    palettes: dict[tuple[str, int], Any] = field(default_factory=dict)


class PreviewAnalysisCache:
    """Retain small source analyses while the source store owns the file."""

    def __init__(self, source_store: PreviewSourceStore):
        self._source_store = source_store
        self._lock = threading.RLock()
        self._sources: dict[str, _SourceAnalysis] = {}
        self._metrics = {
            "metadata_extractions": 0,
            "analysis_samples": 0,
            "palette_fits": 0,
        }
        source_store.add_cleanup_callback(self.release_source)

    @property
    def metrics(self) -> dict[str, int]:
        with self._lock:
            return dict(self._metrics)

    def metadata(
        self,
        source: PreviewSource,
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> dict[str, Any]:
        analysis = self._analysis_for(source.source_id)
        with analysis.lock:
            if analysis.raw_metadata is None:
                analysis.raw_metadata = get_raw_image_metadata(source.original_path)
                with self._lock:
                    self._metrics["metadata_extractions"] += 1
            raw = dict(analysis.raw_metadata)
        return apply_location_to_metadata(raw, latitude, longitude)

    def raw_metadata(self, source: PreviewSource) -> dict[str, Any]:
        """Return cached EXIF values before applying draft coordinates."""
        analysis = self._analysis_for(source.source_id)
        with analysis.lock:
            if analysis.raw_metadata is None:
                analysis.raw_metadata = get_raw_image_metadata(source.original_path)
                with self._lock:
                    self._metrics["metadata_extractions"] += 1
            return dict(analysis.raw_metadata)

    def palette(self, source: PreviewSource, *, original_style: bool, count: int) -> Any:
        if not 1 <= count <= 32:
            raise ValueError("Palette color count must be between 1 and 32.")
        analysis = self._analysis_for(source.source_id)
        algorithm = "pylette-source-v1" if original_style else _PALETTE_VERSION
        key = (algorithm, 7 if original_style else count)
        with analysis.lock:
            cached = analysis.palettes.get(key)
            if cached is not None:
                return cached
            if original_style:
                palette = extract_colors(
                    image=str(source.original_path),
                    palette_size=min(7, source.width * source.height),
                )
            else:
                if analysis.sample is None:
                    with Image.open(source.original_path) as source_image:
                        with ImageOps.exif_transpose(source_image) as oriented:
                            analysis.sample = rgba_analysis_sample(
                                oriented, _ANALYSIS_MAX_EDGE
                            )
                    with self._lock:
                        self._metrics["analysis_samples"] += 1
                palette = extract_dominant_palette(analysis.sample, count)
            analysis.palettes[key] = palette
            with self._lock:
                self._metrics["palette_fits"] += 1
            return palette

    def cached_palette(self, source_id: str, *, original_style: bool, count: int) -> Any | None:
        """Return a completed fit without creating the source entry or sample."""
        algorithm = "pylette-source-v1" if original_style else _PALETTE_VERSION
        key = (algorithm, 7 if original_style else count)
        with self._lock:
            analysis = self._sources.get(source_id)
        if analysis is None:
            return None
        with analysis.lock:
            return analysis.palettes.get(key)

    def release_source(self, source_id: str) -> None:
        with self._lock:
            self._sources.pop(source_id, None)

    def _analysis_for(self, source_id: str) -> _SourceAnalysis:
        with self._lock:
            return self._sources.setdefault(source_id, _SourceAnalysis())
