"""QR export orchestration across URL validation and staged image analysis."""

from services.previews import PreviewService
from services.qr_code_service import (
    MAX_REFERENCE_BYTES,
    MAX_REFERENCE_PIXELS,
    generate_qr_code,
    normalize_hex_color,
    normalize_transparency,
    validate_destination_url,
)


class QrReferenceTooLarge(Exception):
    pass


class QrGenerationService:
    def __init__(self, preview_service: PreviewService):
        self.preview_service = preview_service

    def generate(
        self,
        form,
        reference_image,
        reference_source_id: str | None,
        workspace_id: str,
    ) -> dict:
        destination_url = validate_destination_url(form.get("url"))
        foreground = normalize_hex_color(form.get("foreground"), "Foreground")
        background = normalize_hex_color(form.get("background"), "Background")
        export_format = (form.get("format") or "png").lower()
        if export_format not in {"png", "jpeg"}:
            raise ValueError("Format must be PNG or JPEG.")
        transparent = normalize_transparency(form.get("transparent_background"))
        if transparent and export_format != "png":
            raise ValueError("Transparent backgrounds require PNG format.")

        if reference_source_id:
            with self.preview_service.lease(reference_source_id, workspace_id) as source:
                if source.byte_size > MAX_REFERENCE_BYTES:
                    raise QrReferenceTooLarge()
                if source.width * source.height > MAX_REFERENCE_PIXELS:
                    raise ValueError("Reference images must contain 25 megapixels or fewer.")
                palette_samples = self.preview_service.qr_palette_samples(source)
            return generate_qr_code(
                destination_url=destination_url,
                foreground=foreground,
                background=background,
                export_format=export_format,
                transparent_background=transparent,
                reference_palette_samples=palette_samples,
            )

        return generate_qr_code(
            destination_url=destination_url,
            reference_image=reference_image,
            foreground=foreground,
            background=background,
            export_format=export_format,
            transparent_background=transparent,
        )
