from werkzeug.utils import secure_filename
from processing_scripts.image_transformer import process_image, process_prepared_image
from processing_scripts.metadata_renderers import MetadataRenderOptions
from processing_scripts.helpers import *
import os
import uuid
from Pylette import extract_colors
from PIL import Image, ImageOps
from processing_scripts.color_palette import extract_dominant_palette, palette_color_samples


def process_color_palette(file, num_colors, upload_folder):
    """Extract dominant colors and save them as a row of square tiles."""
    return process_color_palette_result(file, num_colors, upload_folder)["output_path"]


def process_color_palette_result(file, num_colors, upload_folder):
    """Return the saved palette image and colors from the same extraction."""
    with Image.open(file.stream) as image:
        palette = extract_dominant_palette(image, num_colors)

    return save_color_palette_result(palette, upload_folder)


def save_color_palette_result(palette, upload_folder):
    """Save an already extracted palette without fitting the colors again."""

    filename = f"palette_{uuid.uuid4().hex}"
    output_path = os.path.join(upload_folder, filename)
    local_display(
        palette, w=200, h=200, save_to_file=True,
        filename=output_path, extension='png',
    )
    return {
        "output_path": f"{output_path}.png",
        "palette": [
            {
                "hex": "#{:02X}{:02X}{:02X}".format(*rgb),
                "frequency": frequency,
            }
            for rgb, frequency in palette_color_samples(palette)
        ],
    }


'''
Metadata overlay method (API will call this function directly)

Core logic to handle the processing of a singluar image with a requested metadata overlay

Parameters:
- file: The uploaded image file object (werkzeug.datastructures.FileStorage)
- form: The form data containing overlay parameters (flask.request.form)
- upload_folder: The directory path where uploaded and processed images are stored (str)

Returns:
- processed_image_path: The file path of the processed image with metadata overlay (str)
'''
def process_metadata_overlay(file, form, upload_folder):
    original_filename = secure_filename(file.filename)
    unique_prefix = uuid.uuid4().hex[:8]
    filename = f"{unique_prefix}_{original_filename}"
    filepath = os.path.join(upload_folder, filename)
    file.save(filepath)

    return process_metadata_overlay_path(filepath, original_filename, form, upload_folder)


def process_metadata_overlay_path(
    image_path,
    original_filename,
    form,
    upload_folder,
    prepared_metadata=None,
    prepared_palette=None,
):
    # Save the uploaded file
    filename = os.path.basename(image_path)

    # Extract the form data
    address = form.get('address')
    latitude = to_float(form.get('latitude'))
    longitude = to_float(form.get('longitude'))
    photo_title = form.get('photoName')
    aspect_ratio = form.get('aspectRatio', 'Default')
    print(f"Address: {address}, Latitude: {latitude}, Longitude: {longitude}, Photo Title: {photo_title}, Aspect Ratio: {aspect_ratio}")

    # Get the coordinates from the address if provided otherwise just use lat/long
    if latitude is None or longitude is None:
        if address is None:
            raise ValueError("A location must be provided if latitude/longitude are not provided")
        else:
            # Call the Nominatim backed helper
            coordinates = get_coordinates_from_address(address=address)
            latitude, longitude = coordinates

    # Convert the aspect ratio into a valid format if a custom aspect ratio is requested
    print_aspect_ratio = aspect_ratio
    if aspect_ratio == "Custom":
        custom_aspect = form.get('customAspectRatio')
        if not custom_aspect:
            raise ValueError("Invalid custom aspect ratio")
        try:
            width, height = map(int, custom_aspect.split(":"))
            if width <= 0 or height <= 0:
                raise ValueError
            print_aspect_ratio = (width, height)
        except ValueError as exc:
            raise ValueError("Invalid custom aspect ratio") from exc
    elif aspect_ratio != "Default":
        try:
            width, height = map(int, aspect_ratio.split(":"))
            if width <= 0 or height <= 0:
                raise ValueError
            print_aspect_ratio = (width, height)
        except (AttributeError, ValueError) as exc:
            raise ValueError("Invalid aspect ratio") from exc
    else:
        print_aspect_ratio = None

    # Now that we have all of the fields in the desired format we can start working on the metadata overlay
    try:
        render_options = MetadataRenderOptions.from_mapping(form)
        if prepared_metadata is None:
            processed_image = process_image(
                image_path,
                latitude=latitude,
                longitude=longitude,
                photo_title=photo_title,
                print_aspect_ratio=print_aspect_ratio,
                local_save=False,
                render_options=render_options,
                location_label=address,
                original_filename=original_filename,
            )
        else:
            with Image.open(image_path) as source:
                photo = ImageOps.exif_transpose(source)
                photo.load()
            metadata = apply_location_to_metadata(prepared_metadata, latitude, longitude)
            if prepared_palette is None and render_options.show_color_strip:
                if render_options.style == "original":
                    prepared_palette = extract_colors(
                        image=image_path,
                        palette_size=min(7, photo.width * photo.height),
                    )
                else:
                    prepared_palette = extract_dominant_palette(photo, 6)
            processed_image = process_prepared_image(
                photo,
                metadata,
                prepared_palette if render_options.show_color_strip else None,
                photo_title=photo_title,
                location_label=address,
                original_filename=original_filename,
                print_aspect_ratio=print_aspect_ratio,
                render_options=render_options,
            )

        # Save the processed image to return
        processed_image_filename = f"processed_{filename}"
        processed_image_path = os.path.join(upload_folder, processed_image_filename)
        processed_image.save(processed_image_path, quality=100, optimize=True, progressive=True)

        return processed_image_path
    except Exception as e:
        print("Error during image processing:", e)
        raise
