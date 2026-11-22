"""Background processors used by the metadata and border job queue."""

import os
from typing import Any

from PIL import Image, ImageOps

from processing_scripts.helpers import create_simple_border
from processing_scripts.metadata_renderers import MetadataRenderOptions
from services.image_upload_service import process_metadata_overlay_path


def generate_preview_image(source_path: str, preview_path: str, max_dimension: int = 1800) -> None:
    with Image.open(source_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            if "A" in img.getbands():
                background = Image.new("RGB", img.size, "white")
                background.paste(img, mask=img.getchannel("A"))
                img = background
            else:
                img = img.convert("RGB")
        img.thumbnail((max_dimension, max_dimension))
        img.save(preview_path, format="JPEG", quality=82, optimize=True, progressive=True)


def process_border_images(
    job_id: str,
    upload_folder: str,
    items: list[dict[str, Any]],
    border_size: int,
    aspect_ratio: str,
) -> dict[str, Any]:
    outputs = []
    for item in items:
        input_path = item["input_path"]
        original_filename = item["original_filename"]
        filename = os.path.basename(input_path)
        if aspect_ratio == "Default":
            with Image.open(input_path) as img:
                img = ImageOps.exif_transpose(img)
                aspect_ratio_tuple = img.size
        else:
            parts = aspect_ratio.split(":")
            if len(parts) != 2:
                raise ValueError(f"Invalid aspect ratio format: {aspect_ratio}")
            aspect_ratio_tuple = tuple(map(int, parts))

        with Image.open(input_path) as img:
            img = ImageOps.exif_transpose(img)
            processed_image = create_simple_border(img, aspect_ratio_tuple, border_size)

        processed_filename = f"border_{filename}"
        processed_path = os.path.join(upload_folder, processed_filename)
        processed_image.save(processed_path, quality=100, optimize=True, progressive=True)
        preview_filename = f"preview_{os.path.splitext(processed_filename)[0]}.jpg"
        preview_path = os.path.join(upload_folder, preview_filename)
        generate_preview_image(processed_path, preview_path)
        outputs.append({
            "input_filename": original_filename,
            "output_filename": processed_filename,
            "output_path": processed_path,
            "preview_filename": preview_filename,
            "preview_path": preview_path,
            "client_image_id": item.get("client_image_id"),
        })
    return {"job_id": job_id, "outputs": outputs}


def process_metadata_images(
    job_id: str,
    upload_folder: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    outputs = []
    for item in items:
        processed_path = process_metadata_overlay_path(
            image_path=item["input_path"],
            original_filename=item["original_filename"],
            form=item["form"],
            upload_folder=upload_folder,
            prepared_metadata=item.get("prepared_metadata"),
            prepared_palette=item.get("prepared_palette"),
        )
        preview_filename = f"preview_{os.path.splitext(os.path.basename(processed_path))[0]}.jpg"
        preview_path = os.path.join(upload_folder, preview_filename)
        generate_preview_image(processed_path, preview_path)
        outputs.append({
            "input_filename": item["original_filename"],
            "output_filename": os.path.basename(processed_path),
            "output_path": processed_path,
            "preview_filename": preview_filename,
            "preview_path": preview_path,
            "client_image_id": item.get("client_image_id"),
            "metadata_options": MetadataRenderOptions.from_mapping(item["form"]).as_payload(),
            "photo_title": item["form"].get("photoName", ""),
        })
    return {"job_id": job_id, "outputs": outputs}
