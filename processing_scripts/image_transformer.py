"""Prepare metadata once, dispatch a composition, then apply print sizing."""

from pathlib import Path
import math

from PIL import Image, ImageOps

from processing_scripts.canvas_limits import checked_size
from processing_scripts.color_palette import extract_colors, extract_dominant_palette
from processing_scripts.helpers import (
    get_image_metadata, get_proportions, save_image, setup_print_padding_for_size,
)
from processing_scripts.metadata_renderers import (
    MetadataRenderContext,
    MetadataRenderOptions,
    RENDERERS,
    metadata_composition_size,
    pad_to_ratio,
    ratio_canvas_size,
)


def process_prepared_image(
    photo: Image.Image,
    metadata: dict,
    palette,
    *,
    photo_title: str | None = None,
    location_label: str | None = None,
    original_filename: str | None = None,
    used_for_print: bool = True,
    print_aspect_ratio: tuple[int, int] | None = None,
    render_options: MetadataRenderOptions | None = None,
    max_preview_dimension: int | None = None,
    original_photo_width: int | None = None,
) -> Image.Image:
    """Render an already oriented photo with reusable metadata and palette."""
    options = render_options or MetadataRenderOptions()
    context = MetadataRenderContext(
        photo=photo,
        metadata=metadata,
        title=photo_title,
        location=(location_label or "").strip(),
        palette=palette,
        filename_title=Path(original_filename or "image").stem,
        ratio_label=f"{print_aspect_ratio[0]}:{print_aspect_ratio[1]}" if print_aspect_ratio else "DEFAULT",
        original_photo_width=original_photo_width or photo.width,
    )
    if max_preview_dimension is not None and max_preview_dimension <= 0:
        raise ValueError("Preview dimension must be positive")

    composition_size = metadata_composition_size(context, options)

    if options.style == "original":
        if used_for_print:
            horizontal, vertical = setup_print_padding_for_size(
                photo.size, composition_size, 400, print_aspect_ratio
            )
        else:
            horizontal = vertical = get_proportions(photo.width, photo.height, 600)
        padding = (horizontal, vertical, horizontal, vertical)
        canvas_size = (composition_size[0] + horizontal * 2, composition_size[1] + vertical * 2)
    elif print_aspect_ratio is not None:
        canvas_size = ratio_canvas_size(composition_size, print_aspect_ratio)
        padding = None
    else:
        canvas_size = composition_size
        padding = None

    if max_preview_dimension is None:
        checked_size(*canvas_size)
        composition = RENDERERS[options.style](context, options)
        if options.style == "original":
            checked_size(
                composition.width + padding[0] + padding[2],
                composition.height + padding[1] + padding[3],
            )
            return ImageOps.expand(composition, border=padding, fill=options.background)
        if print_aspect_ratio is not None:
            return pad_to_ratio(composition, print_aspect_ratio, options.background)
        return composition

    scale = min(1.0, max_preview_dimension / max(canvas_size))
    final_size = checked_size(
        max(1, math.ceil(canvas_size[0] * scale)),
        max(1, math.ceil(canvas_size[1] * scale)),
    )
    rendered_size = checked_size(
        max(1, round(composition_size[0] * scale)),
        max(1, round(composition_size[1] * scale)),
    )
    composition = RENDERERS[options.style](context, options)
    if rendered_size != composition.size:
        composition = composition.resize(rendered_size, Image.Resampling.LANCZOS)
    result = Image.new("RGB", final_size, options.background)
    result.paste(
        composition,
        ((final_size[0] - composition.width) // 2, (final_size[1] - composition.height) // 2),
    )
    return result


def process_image(
    image_path: str,
    latitude: float = None,
    longitude: float = None,
    used_for_print=True,
    print_aspect_ratio: tuple[int, int] = None,
    photo_title: str = None,
    local_save: bool = False,
    render_options: MetadataRenderOptions | None = None,
    location_label: str | None = None,
    original_filename: str | None = None,
    original_photo_width: int | None = None,
) -> Image.Image:
    """Build a full-resolution, uncropped metadata composition.

    Existing callers default to Original and its historical print sizing.
    The new styles keep their natural dimensions unless a ratio is supplied.
    """
    options = render_options or MetadataRenderOptions()
    with Image.open(image_path) as source:
        photo = ImageOps.exif_transpose(source)
        photo.load()
    metadata = get_image_metadata(image_path, latitude, longitude)
    palette = None
    if options.show_color_strip:
        if options.style == "original":
            palette = extract_colors(image=image_path, palette_size=min(7, photo.width * photo.height))
        else:
            palette = extract_dominant_palette(photo, 6)
    result = process_prepared_image(
        photo,
        metadata,
        palette,
        photo_title=photo_title,
        location_label=location_label,
        original_filename=original_filename or image_path,
        used_for_print=used_for_print,
        print_aspect_ratio=print_aspect_ratio,
        render_options=options,
        original_photo_width=original_photo_width,
    )
    if local_save:
        destination = "C:/Users/rahul/OneDrive/Pictures/Switzerland 2024/Image Transformer JPGs/"
        save_image(result, image_path, destination + ("Prints/" if used_for_print else ""))
    return result
