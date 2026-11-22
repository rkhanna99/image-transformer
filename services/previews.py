"""Shared preview source analysis, scheduling, and image rendering."""

from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import threading
from typing import Any

from PIL import Image

from processing_scripts.color_palette import palette_color_samples
from processing_scripts.image_transformer import process_prepared_image
from processing_scripts.metadata_renderers import MetadataRenderOptions
from services.preview_analysis import PreviewAnalysisCache
from services.preview_source_store import PreviewSourceCapacity, PreviewSourceStore


class PreviewBusy(Exception):
    def __init__(self, message: str = "A preview is already processing. Try again shortly."):
        super().__init__(message)


class PreviewService:
    def __init__(
        self,
        source_store: PreviewSourceStore,
        analysis_cache: PreviewAnalysisCache,
        compute_slot: threading.BoundedSemaphore,
        metadata_render_slot: threading.BoundedSemaphore,
    ):
        self.source_store = source_store
        self.analysis_cache = analysis_cache
        self.compute_slot = compute_slot
        self.metadata_render_slot = metadata_render_slot
        self.renderer = process_prepared_image

    @contextmanager
    def lease(self, source_id: str, workspace_id: str):
        with self.source_store.lease(source_id, workspace_id) as source:
            yield source

    def display_path(self, source) -> Path:
        if source.display_path and source.display_path.is_file():
            return self.source_store.create_display_image(source)
        if not self.compute_slot.acquire(blocking=False):
            raise PreviewSourceCapacity("An image is being prepared. Try again shortly.")
        try:
            return self.source_store.create_display_image(source)
        finally:
            self.compute_slot.release()

    def palette(self, source, *, original_style: bool, count: int):
        cached = self.analysis_cache.cached_palette(
            source.source_id,
            original_style=original_style,
            count=count,
        )
        if cached is not None:
            return cached
        if not self.compute_slot.acquire(blocking=False):
            raise PreviewBusy()
        try:
            return self.analysis_cache.palette(
                source,
                original_style=original_style,
                count=count,
            )
        finally:
            self.compute_slot.release()

    def palette_preview(self, source, count: int) -> list[dict[str, Any]]:
        palette = self.palette(source, original_style=False, count=count)
        return [
            {
                "hex": "#{:02X}{:02X}{:02X}".format(*rgb),
                "frequency": frequency,
            }
            for rgb, frequency in palette_color_samples(palette)
        ]

    def qr_palette_samples(self, source) -> list[tuple[tuple[int, int, int], float]]:
        try:
            palette = self.palette(source, original_style=False, count=7)
        except ValueError as exc:
            if str(exc) == "The image has no visible pixels.":
                return []
            raise
        return palette_color_samples(palette)

    def metadata_preview(
        self,
        source,
        *,
        title: str,
        address: str,
        options: MetadataRenderOptions,
        ratio: tuple[int, int] | None,
        coordinates: tuple[float, float] | None,
    ) -> BytesIO:
        display_path = self.display_path(source)
        with Image.open(display_path) as display:
            photo = display.copy()
        metadata = self.analysis_cache.metadata(
            source,
            *(coordinates if coordinates is not None else (None, None)),
        )
        palette = None
        if options.show_color_strip:
            palette = self.palette(
                source,
                original_style=options.style == "original",
                count=7 if options.style == "original" else 6,
            )
        if not self.metadata_render_slot.acquire(blocking=False):
            raise PreviewBusy("A metadata preview is already rendering. Try again shortly.")
        try:
            rendered = self.renderer(
                photo,
                metadata,
                palette,
                photo_title=title.strip() or None,
                location_label=address.strip(),
                original_filename=source.original_filename,
                print_aspect_ratio=ratio,
                render_options=options,
                max_preview_dimension=1200,
                original_photo_width=source.width,
            )
        finally:
            self.metadata_render_slot.release()
        output = BytesIO()
        rendered.save(output, format="JPEG", quality=82, optimize=False)
        output.seek(0)
        return output
