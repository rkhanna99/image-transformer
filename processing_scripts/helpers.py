import json, string, os, piexif, shutil, numpy as np, pytz, math
from geopy.geocoders import Nominatim
from geopy.exc import GeocoderServiceError, GeocoderTimedOut
import logging
from PIL import Image, ImageOps, ExifTags, ImageDraw, ImageFont
from PIL.ExifTags import TAGS, GPSTAGS
from datetime import datetime
from functools import lru_cache
from timezonefinder import TimezoneFinder
from typing import Any
from math import gcd
from fractions import Fraction
from processing_scripts.canvas_limits import checked_size

_STANDARD_SHUTTER_SPEED_LABELS = (
    "1/8000", "1/6400", "1/5000", "1/4000", "1/3200", "1/2500",
    "1/2000", "1/1600", "1/1250", "1/1000", "1/800", "1/640",
    "1/500", "1/400", "1/320", "1/250", "1/200", "1/160", "1/125",
    "1/100", "1/80", "1/60", "1/50", "1/40", "1/30", "1/25", "1/20",
    "1/15", "1/13", "1/10", "1/8", "1/6", "1/5", "1/4", "1/3",
    "1/2.5", "1/2", "1/1.6", "1/1.3", "1", "1.3", "1.6", "2", "2.5",
    "3", "4", "5", "6", "8", "10", "13", "15", "20", "25", "30",
)
_STANDARD_SHUTTER_SPEEDS = tuple(
    (1 / float(label[2:]) if label.startswith("1/") else float(label), label)
    for label in _STANDARD_SHUTTER_SPEED_LABELS
)

# Helper Functions
# --------------------------------------------------------------------

# Helper function to read metadata without tying it to the current draft location.
def get_raw_image_metadata(image_path):
    """
    Extract and sanitize camera, capture-time, and GPS values once for reuse.

    Parameters:
        image_path (str): Path to the image file.
        latitude (float, optional): Latitude coordinate to embed in the GPS metadata. Defaults to None.
        longitude (float, optional): Longitude coordinate to embed in the GPS metadata. Defaults to None.

    Returns:
        dict: A dictionary containing the cleaned and formatted image metadata, including 'GPSInfo' 
        if GPS coordinates are provided. Fields include shutter speed, date and time adjustments based 
        on timezone, and sanitized EXIF data.
    """
    with Image.open(image_path) as img:
        exif = img.getexif()
        metadata = {ExifTags.TAGS[key]: value for key, value in exif.items() if key in ExifTags.TAGS}
        # Most camera capture settings live in the nested Exif IFD rather than
        # the top-level IFD. Pillow exposes those entries separately.
        try:
            exif_ifd = exif.get_ifd(ExifTags.IFD.Exif)
        except (AttributeError, KeyError, TypeError, ValueError):
            exif_ifd = {}
        metadata.update({
            ExifTags.TAGS[key]: value
            for key, value in exif_ifd.items()
            if key in ExifTags.TAGS
        })
        gps_ifd = {}
        try:
            gps_ifd = exif.get_ifd(ExifTags.IFD.GPSInfo)
        except (AttributeError, KeyError, TypeError, ValueError):
            gps_ifd = {}
        gps_metadata = {
            ExifTags.GPSTAGS[key]: value
            for key, value in gps_ifd.items()
            if key in ExifTags.GPSTAGS
        }

        # User-supplied coordinates describe this composition even when the
        # source file has no GPS information. Zero is a valid coordinate.
        cleaned_metadata = {}
        for key, value in (metadata | gps_metadata).items():
            if isinstance(value, bytes):
                value = value.decode("ascii", errors="ignore")
            if isinstance(value, str):
                value = "".join(character for character in value if character in string.printable).strip()
            cleaned_metadata[key] = value

        exposure = cleaned_metadata.get("ExposureTime")
        cleaned_metadata["ShutterSpeedValue"] = format_shutter_speed(exposure) if exposure is not None else None

        capture_date = cleaned_metadata.get("DateTimeOriginal")
        if capture_date:
            try:
                datetime.strptime(capture_date, "%Y:%m:%d %H:%M:%S")
            except (TypeError, ValueError):
                cleaned_metadata["DateTimeOriginal"] = None
        return cleaned_metadata


def apply_location_to_metadata(metadata: dict[str, Any], latitude: float = None, longitude: float = None):
    """Apply user coordinates and their timezone-derived capture time to raw EXIF."""
    result = dict(metadata)
    if latitude is not None and longitude is not None:
        result.update({
            "GPSLatitudeRef": "N" if latitude >= 0 else "S",
            "GPSLatitude": to_dms(abs(latitude), "lat")[0],
            "GPSLongitudeRef": "E" if longitude >= 0 else "W",
            "GPSLongitude": to_dms(abs(longitude), "lon")[0],
        })
        if result.get("DateTimeOriginal"):
            result["DateTimeOriginal"] = change_timezone((latitude, longitude), result)
    return result


# Keep the existing entry point and its output behavior for current callers.
def get_image_metadata(image_path, latitude: float = None, longitude: float = None):
    return apply_location_to_metadata(get_raw_image_metadata(image_path), latitude, longitude)





# Helper function that will get the shutter speed in the correct format given the 'ShutterSpeedValue' from the metadata
def format_shutter_speed(ExposureTime: float) -> str:
    """
    Formats the exposure time to the closest standard shutter speed label.

    Parameters:
        ExposureTime (float): The exposure time from the metadata, in seconds.

    Returns:
        str: A unitless label such as "1.6", "2.5", or "1/125".
    """
    try:
        exposure_time = float(ExposureTime)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return ""
    if not math.isfinite(exposure_time) or exposure_time <= 0:
        return ""
    return min(_STANDARD_SHUTTER_SPEEDS, key=lambda speed: abs(speed[0] - exposure_time))[1]


@lru_cache(maxsize=1)
def _timezone_finder():
    return TimezoneFinder()


# Helper function to update the DateTimeOriginal based on the coordinates of the picture
def change_timezone(coordinates: tuple[float, float],  metadata: dict[str, Any]) -> str:
    """
    Adjusts the 'DateTimeOriginal' field in metadata based on the local timezone of the provided coordinates.

    Parameters:
        coordinates (tuple): A tuple of latitude and longitude (float) representing the picture's location.
        metadata (dict): A dictionary of metadata that includes 'DateTimeOriginal', formatted as "%Y:%m:%d %H:%M:%S".

    Returns:
        str: The adjusted date and time as a string in the format "%m/%d/%Y %H:%M:%S" based on the local timezone.
             If the timezone cannot be determined, returns the original 'DateTimeOriginal' value.
    """
    # Get the DateTimeOriginal field from the metadata
    try:
        original_datetime = datetime.strptime(metadata['DateTimeOriginal'], "%Y:%m:%d %H:%M:%S")
    except (KeyError, TypeError, ValueError):
        return metadata.get('DateTimeOriginal', '')

    # Set the EST timezone
    est = pytz.timezone("America/New_York")
    original_datetime_est = est.localize(original_datetime)

    # Find the timezone of the given coordinates
    tf = _timezone_finder()
    timezone_str = tf.timezone_at(lat=coordinates[0], lng=coordinates[1])
    if not timezone_str:
        return metadata['DateTimeOriginal']
    
    # Adjust the timezone
    local_timezone = pytz.timezone(timezone_str)
    local_datetime = original_datetime_est.astimezone(local_timezone)
    formatted_local_datetime = local_datetime.strftime("%m/%d/%Y %H:%M:%S")
    return formatted_local_datetime

# Helper function to dynamically determine the font size given an image
def calculate_font_size(image, scale_factor):
    font_size = int(min(image.size) * scale_factor)
    return font_size

# Helper function that will make adjustments to the font size if we detect any overlapping text (Compare by line)
def adjust_line_font(
    left_text: str,
    right_text: str,
    font_path: str,
    initial_font_size: int,
    image_width: int,
    min_font_size: int = 10,
):
    # Set a default gap of 10 pixels and minimum font size
    gap = 10
    initial_font_size = max(1, int(initial_font_size))
    min_font_size = min(max(1, min_font_size), initial_font_size)

    # Text bounds do not depend on a backing surface large enough for the text.
    checked_size(1, 1)
    image = Image.new('RGB', (1, 1), color=(255, 255, 255))
    draw = ImageDraw.Draw(image)

    # Load the font
    try:
        font = ImageFont.truetype(font_path, initial_font_size)
        custom_font_loaded = True
    except IOError:
        font = ImageFont.load_default()
        custom_font_loaded = False
    
    while True:
        left_end_x = draw.textbbox((0, 0), left_text, font=font)[2]
        right_width = draw.textbbox((0, 0), right_text, font=font)[2]
        right_start_x = image_width - right_width

        if left_end_x + gap < right_start_x:
            # No overlap, return the current font size
            new_font_size = max(1, int(getattr(font, "size", initial_font_size) or initial_font_size))
            break

        if not custom_font_loaded:
            new_font_size = max(1, int(getattr(font, "size", initial_font_size) or initial_font_size))
            break

        if font.size > min_font_size:
            # Reduce the font size and try again
            new_font_size = font.size - 1
            try:
                font = ImageFont.truetype(font_path, new_font_size)
            except (OSError, ValueError):
                font = ImageFont.load_default()
                custom_font_loaded = False
        else:
            # If we reach the minimum font size, break the loop
            new_font_size = min_font_size
            break

    scale_factor = new_font_size / max(1, initial_font_size)
    return new_font_size, scale_factor


# Helper function to create an image with metadata details and dimensions of orginal image (Optional Image name too)
def metadata_header_size(img_width: int, img_height: int) -> tuple[int, int]:
    """Return the exact header surface dimensions used by the renderer."""
    height = max(1, img_height // 11 if img_width > img_height else img_height // 13)
    return img_width, height


def local_display_size(number_of_colors: int, w: float, h: float) -> tuple[int, int]:
    """Return the exact integer surface size used by ``local_display``."""
    return int(w * number_of_colors), int(h)


def generate_metadata_image(
    metadata: dict[str, Any],
    img_width: int,
    img_height: int,
    img_name: str = None,
    *,
    background=(255, 255, 255),
    foreground=(0, 0, 0),
    show_gps=True,
    min_font_size: int = 10,
) -> Image:
    """
    Creates an image overlay with metadata details, formatted according to the dimensions of the 
    original image. Optionally includes the image name and GPS metadata if provided.

    Parameters:
        metadata (dict): A dictionary of metadata values, including camera and lens details, 
                         GPS coordinates, and settings like ISO, shutter speed, and f-number.
        img_width (int): Width of the original image in pixels.
        img_height (int): Height of the original image in pixels.
        img_name (str, optional): Name of the image to display in the overlay, if provided.

    Returns:
        Image: A new PIL Image instance containing the metadata overlay, with text positioned 
               and formatted based on image orientation and size.
    """
    # Plan and check the exact integer header dimensions before allocating.
    width, height = metadata_header_size(img_width, img_height)
    checked_size(width, height)

    # Set our font and image sizes depending on whether we have a landscape or portrait picture this will be the initial size
    if img_width > img_height:
        image = Image.new('RGB', (width, height), color=background)
        larger_font_size = calculate_font_size(image, 0.30)
        smaller_font_size = calculate_font_size(image, 0.25)
    else:
        image = Image.new('RGB', (width, height), color=background)
        larger_font_size = calculate_font_size(image, 0.236)
        smaller_font_size = calculate_font_size(image, 0.197)

    draw = ImageDraw.Draw(image)

    # Load a font
    try:
        font_root = os.path.join(os.path.dirname(__file__), "..", "fonts")
        font_bold = ImageFont.truetype(os.path.join(font_root, "timesbd.ttf"), max(1, larger_font_size))
        font_regular = ImageFont.truetype(os.path.join(font_root, "times.ttf"), max(1, smaller_font_size))
    except (OSError, ValueError):
        font_bold = ImageFont.load_default()
        font_regular = ImageFont.load_default()

    camera_parts = [str(metadata[key]).strip() for key in ("Make", "Model") if metadata.get(key)]
    camera = " ".join(camera_parts)
    gps_available = all(metadata.get(key) is not None for key in (
        "GPSLatitude", "GPSLatitudeRef", "GPSLongitude", "GPSLongitudeRef",
    ))
    location = format_gps_decimal(metadata) if gps_available and show_gps else ""
    first_line_left = str(img_name).strip() if img_name else camera
    if img_name and location:
        first_line_left = f"{first_line_left} ({location})"
    first_line_right = "   ".join(
        part for part in (
            f"f/{metadata['FNumber']}" if metadata.get("FNumber") is not None else "",
            f"{metadata['ShutterSpeedValue']}s" if metadata.get("ShutterSpeedValue") else "",
            f"ISO {metadata['ISOSpeedRatings']}" if metadata.get("ISOSpeedRatings") is not None else "",
        ) if part
    )

    lens_parts = [str(metadata[key]).strip() for key in ("LensMake", "LensModel") if metadata.get(key)]
    second_line_left = " ".join(lens_parts) if lens_parts else camera
    second_line_right = str(metadata.get("DateTimeOriginal") or "")

    # Check if we need to adjust the font size based on the text length of the first line
    first_line_left = first_line_left or "Photo metadata"
    font_path = os.path.join(os.path.dirname(__file__), "..", "fonts", "timesbd.ttf")
    adjusted_font_size, scale_factor = adjust_line_font(
        first_line_left,
        first_line_right,
        font_path,
        max(1, larger_font_size),
        img_width,
        min_font_size,
    )
    if adjusted_font_size != larger_font_size:
        # Recalculate the font sizes based on the new adjusted font size
        larger_font_size = adjusted_font_size
        smaller_font_size = int(smaller_font_size * scale_factor)
        try:
            font_bold = ImageFont.truetype(font_path, max(1, larger_font_size))
            font_regular = ImageFont.truetype(os.path.join(os.path.dirname(__file__), "..", "fonts", "times.ttf"), max(1, smaller_font_size))
        except (OSError, ValueError):
            font_bold = ImageFont.load_default()
            font_regular = ImageFont.load_default()

    # Calculate the starting positions for the text lines based on the image dimensions
    first_line_start = min(image.height - 1, get_proportions(img_width, img_height, 50))
    second_line_start = min(image.height - 1, get_proportions(img_width, img_height, 250))

    # First line left side (Bold)
    draw.text((0, first_line_start), first_line_left, font=font_bold, fill=foreground)
    #draw.text((51, 50), first_line_left, font=font, fill=foreground)

    # First line right side (Bold)
    if first_line_right:
        bbox = draw.textbbox((0, 0), first_line_right, font=font_bold)
        text_width = bbox[2] - bbox[0]
        draw.text((image.width - text_width, first_line_start), first_line_right, font=font_bold, fill=foreground)
    #draw.text((image.width - text_width - 49, 50), first_line_right, font=font, fill=foreground)


    # Second line left side
    if second_line_left:
        draw.text((0, second_line_start), second_line_left, font=font_regular, fill=foreground)

    # Second line right side
    if second_line_right:
        bbox = draw.textbbox((0, 0), second_line_right, font=font_regular)
        text_width = bbox[2] - bbox[0]
        draw.text((image.width - text_width, second_line_start), second_line_right, font=font_regular, fill=foreground)

    return image

# Helper method to get the aspect ratio of an image
def get_aspect_ratio(img: Image) -> tuple[int, int]:
    """
    Calculates and returns the simplified aspect ratio of an image.

    Parameters:
        img (Image): A PIL Image instance.

    Returns:
        tuple[int, int]: The aspect ratio as a simplified fraction (width, height).
    """
    width, height = img.size

    # Calculate the GCD to simplify the ratio
    ratio_gcd = gcd(width, height)

    # Divide width and height to get the simplified ratio
    aspect_ratio = (width // ratio_gcd, height // ratio_gcd)

    return aspect_ratio

# Helper method to calculate the padding(border), assume that the target padding is for the longer side
def calculate_padding_for_aspect_ratio(img: Image, aspect_ratio: tuple[int, int], target_padding: int):
    """
    Calculates the horizontal and vertical padding needed to achieve the target padding 
    on the longer side while maintaining the specified aspect ratio.

    Parameters:
        img (Image): A PIL Image instance.
        aspect_ratio (tuple[int, int]): The desired aspect ratio as a simplified fraction (width, height).
        target_padding (int): The desired padding size for the longer side of the image.

    Returns:
        tuple[int, int]: The calculated horizontal and vertical padding values.
    """
    img_width, img_height = img.size
    img_ratio = img_width / img_height

    # Initialize the padding values to None
    horizontal_padding = None
    vertical_padding = None

     # Handle square images explicitly
    if img_width == img_height:
        # Decide based on desired aspect ratio
        if aspect_ratio[0] >= aspect_ratio[1]:
            horizontal_padding = target_padding
            # Compute vertical padding for matching aspect ratio
            new_width = img_width + (2 * horizontal_padding)
            vertical_padding = int(((new_width * aspect_ratio[1]) / aspect_ratio[0] - img_height) / 2)
        else:
            vertical_padding = target_padding
            # Compute horizontal padding for matching aspect ratio
            new_height = img_height + (2 * vertical_padding)
            horizontal_padding = int(((new_height * aspect_ratio[0]) / aspect_ratio[1] - img_width) / 2)

    # Non-square images
    elif img_width > img_height:
        vertical_padding = target_padding
        new_height = img_height + (2 * vertical_padding)
        horizontal_padding = int(((new_height * aspect_ratio[0]) / aspect_ratio[1] - img_width) / 2)
    else:
        horizontal_padding = target_padding
        new_width = img_width + (2 * horizontal_padding)
        vertical_padding = int(((new_width * aspect_ratio[1]) / aspect_ratio[0] - img_height) / 2)

    # Ensure no negative paddings
    horizontal_padding = max(0, int(horizontal_padding))
    vertical_padding = max(0, int(vertical_padding))

    return horizontal_padding, vertical_padding


# Helper function to dynamically get the border size, whitespace between image and palette, and other proportions (40 MP image with a 3:2 aspect ratio should have border of 750)
def get_proportions(image_width: int, image_height: int, reference_value: int) -> int:
    """
    Dynamically calculates a proportional value (e.g., border size or spacing) 
    based on the dimensions of an image relative to a reference image.

    Parameters:
        image_width (int): The width of the image in pixels.
        image_height (int): The height of the image in pixels.
        reference_value (int): A reference value (e.g., border size) for a predefined image size.

    Returns:
        int: The calculated proportional value for the given image dimensions.
    """
    # Set our values for a reference border size
    reference_width = 7728
    reference_height = 5152
    reference_border_size = reference_value

    image_min, image_max = sorted([image_width, image_height])
    ref_min, ref_max = sorted([reference_width, reference_height])

    proportion = image_min / ref_min

    border_size = int(reference_border_size * proportion)

    return border_size


# Helper function to determine if we need to save the color palatte
def save_palette() -> bool:
    """
    Determines whether to save the color palette image based on the existence of a file.

    Returns:
        bool: `True` if the color palette file does not exist and should be saved; 
              `False` if the file already exists.
    """
    if os.path.isfile("./color_palette.jpg"):
        return False
    else:
        return True
    
# Helper function get image dimensions
def get_dimensions(img):
    """
    Retrieves the dimensions of an image.

    Parameters:
        img: A PIL Image instance.

    Returns:
        dict: A dictionary containing the image's width (`img_width`) and height (`img_height`) in pixels.
    """
    return {"img_width": img.width, "img_height": img.height}

# Helper function to define dimensions for our palette from our base image
def get_palette_dimensions(img, num_colors):
    """
    Calculates the dimensions for a color palette based on the dimensions of the base image.

    Parameters:
        img: A PIL Image instance representing the base image.
        num_colors (int): The number of colors to include in the palette.

    Returns:
        dict: A dictionary containing the calculated palette width (`palette_width`) and 
              height (`palette_height`) in pixels.
    """
    img_dimensions = get_dimensions(img)
    palette_width = img_dimensions["img_width"] / num_colors
    palette_height = (10 / 100) * img_dimensions["img_height"]
    return {"palette_width": palette_width, "palette_height": palette_height}

# Render an application palette as square color tiles.
def local_display(self, w: float = 50.0, h: float = 50.0, save_to_file: bool = False, filename: str = "color_palette", extension: str = "jpg",) -> Image:
    """
    Displays the color palette as an image, with an option for saving the image.

    Parameters:
        w (float): Width of each color component.
        h (float): Height of each color component.
        save_to_file (bool): Whether to save the file or not.
        filename (str): Filename.
        extension (str): File extension.
    """
    # Cast width and height to int for image creation
    img_width, img_height = local_display_size(self.number_of_colors, w, h)
    checked_size(img_width, img_height)
    
    img = Image.new("RGB", size=(img_width, img_height))
    arr = np.asarray(img).copy()
    
    for i in range(self.number_of_colors):
        c = self.colors[i]
        # Use int casts for pixel operations
        arr[:, int(i * w) : int((i + 1) * w), :] = c.rgb
    
    img = Image.fromarray(arr, "RGB")

    # Display the Palette only if it doesn't exist
    # if save_palette() == True:
    #     img.show()

    if save_to_file:
        img.save(f"{filename}.{extension}")

    return img

# Helper function to save the new image in the highest quality possible
def save_image(image_to_save: Image, original_image_path: str, destination_folder: str):
    """
    Saves an image in the highest quality possible with options for handling 
    existing files in the destination folder.

    Parameters:
        image_to_save (Image): A PIL Image instance to be saved.
        original_image_path (str): The file path of the original image.
        destination_folder (str): The folder where the new image should be saved.

    Behavior:
        - If the file already exists, the user is prompted to choose one of three options:
          save a new version, replace the existing file, or skip saving.
        - Saves the image with quality 100, optimized and progressive settings.
    """
    base_name = os.path.basename(original_image_path).split(".")[0] + "_IT"
    new_file_name = base_name + ".jpg"

    new_path = os.path.join(destination_folder, new_file_name)

    # Check if the file exists already, if it does then we give the user the option to save it again
    if os.path.exists(new_path):
        user_input = input(f"{new_file_name} already exists. Chosose an option - Save a new version(y), Replace(r), Don't save(n): ").strip().lower()

        # Save a new version
        if user_input == "y":
            counter = 1
            while os.path.exists(new_path):
                new_file_name = f"{base_name}_{counter}.jpg"
                new_path = os.path.join(destination_folder, new_file_name)
                counter += 1
            # Save the image utilizing the counter
            image_to_save.save(new_path, quality=100, optimize=True, progressive=True)
        # Replace the current version
        elif user_input == "r":
            image_to_save.save(new_path, quality=100, optimize=True, progressive=True)
        # Don't save the file
        else:
            return
    else:
        image_to_save.save(new_path, quality=100, optimize=True, progressive=True)


# Helper function to determine which Aspect ratio is the best to use given an image (Used for prints)
# We would later use this to determine how much of a border we should add
def best_aspect_ratios_for_padding(image_width, image_height):
    """
    Determines the best aspect ratios for padding an image to fit standard print dimensions.

    Parameters:
        image_width (int): The width of the image in pixels.
        image_height (int): The height of the image in pixels.

    Returns:
        list[dict]: A list of dictionaries sorted by minimal total padding, where each dictionary includes:
            - `aspect_ratio` (str): The target aspect ratio as a string (e.g., "4:5").
            - `width_padding` (int): The additional width padding required in pixels.
            - `height_padding` (int): The additional height padding required in pixels.
            - `total_padding` (int): The total padding (width + height) required in pixels.
    """
    # Determine the orientation of the image
    is_portrait = image_height > image_width
    
    # Set aspect ratios based on orientation
    if is_portrait:
        aspect_ratios = [(4, 5), (2, 3), (3, 4), (9, 16), (8, 10), (11, 14)]  # Portrait-friendly ratios
    else:
        aspect_ratios = [(5, 4), (3, 2), (4, 3), (16, 9), (10, 8), (14, 11)]  # Landscape-friendly ratios

    padding_options = []
    
    # Iterate through each aspect ratio and calculate required padding
    for (w_ratio, h_ratio) in aspect_ratios:
        target_ratio = w_ratio / h_ratio
        
        # Calculate the target dimensions based on the current image's orientation
        if image_width / image_height < target_ratio:
            # Image is too tall; add padding to width
            target_width = int(image_height * target_ratio)
            width_padding = target_width - image_width
            height_padding = 0
        else:
            # Image is too wide; add padding to height
            target_height = int(image_width / target_ratio)
            width_padding = 0
            height_padding = target_height - image_height

        # Total padding to achieve this aspect ratio
        total_padding = width_padding + height_padding
        padding_options.append({
            'aspect_ratio': f"{w_ratio}:{h_ratio}",
            'width_padding': width_padding,
            'height_padding': height_padding,
            'total_padding': total_padding
        })
    
    # Sort by the least total padding required
    padding_options.sort(key=lambda x: x['total_padding'])
    
    # Return the best options (with minimal padding) for resizing
    return padding_options

# Helper function that will be used to setup the padding for an image we want to create for a print
def setup_print_padding(original_image: Image, stacked_image: Image, base_pad_value: int=400, desired_aspect_ratio: tuple[int, int]=None) -> tuple[int, int]:
    """Return symmetric padding that contains the composition at the target ratio."""
    return setup_print_padding_for_size(
        original_image.size, stacked_image.size, base_pad_value, desired_aspect_ratio
    )


def setup_print_padding_for_size(
    original_size: tuple[int, int],
    stacked_size: tuple[int, int],
    base_pad_value: int = 400,
    desired_aspect_ratio: tuple[int, int] = None,
) -> tuple[int, int]:
    """Plan print padding from image sizes without constructing a canvas."""
    base_pad_value = max(0, int(base_pad_value))
    original_width, original_height = original_size
    content_width, content_height = stacked_size
    vertical_padding = get_proportions(original_width, original_height, base_pad_value)
    target_width, target_height = desired_aspect_ratio or (original_width, original_height)
    if target_width <= 0 or target_height <= 0:
        raise ValueError("Aspect ratio dimensions must be positive")
    target_ratio = target_width / target_height
    padded_content_height = content_height + 2 * vertical_padding
    if content_width / padded_content_height < target_ratio:
        target_canvas_width = math.ceil(padded_content_height * target_ratio)
        horizontal_padding = math.ceil((target_canvas_width - content_width) / 2)
    else:
        target_canvas_height = math.ceil(content_width / target_ratio)
        vertical_padding = max(vertical_padding, math.ceil((target_canvas_height - content_height) / 2))
        horizontal_padding = 0
    return (horizontal_padding, vertical_padding)


# ------------------------------------------------------ Location Helper Functions ------------------------------------------------------

# Helper function to get the coordinates from an address input by the user
def get_coordinates_from_address(address: str) -> tuple[float, float]:
    if not address or not address.strip():
        raise ValueError("Enter an address or a complete latitude and longitude pair")
    try:
        loc = Nominatim(user_agent="image_transformer", timeout=10)
        location = loc.geocode(address.strip())
    except (GeocoderTimedOut, GeocoderServiceError, OSError) as exc:
        logging.getLogger("image_transformer.geocoding").warning(
            "Geocoding failed event=location_lookup_failed error_class=%s",
            type(exc).__name__,
        )
        raise ValueError("Could not look up this address. Check your connection and try again.") from exc
    if location:
        return (location.latitude, location.longitude)
    raise ValueError("Could not find this address. Try a more specific location.")
    

# Helper function to format GPS metadata to a string
def format_gps_decimal(metadata):
    """
    Formats GPS metadata into a human-readable string with latitude and longitude in decimal degrees.

    Parameters:
        metadata (dict): A dictionary containing GPS metadata, specifically 'GPSLatitude', 
                         'GPSLatitudeRef', 'GPSLongitude', and 'GPSLongitudeRef'.

    Returns:
        str: A formatted string with latitude and longitude in decimal degrees (e.g., "37.7749° N, 122.4194° W"). 
             Returns "Insufficient GPS metadata" if required metadata is missing.
    """
    if not all(metadata.get(key) is not None for key in ('GPSLatitude', 'GPSLatitudeRef', 'GPSLongitude', 'GPSLongitudeRef')):
        return ""
    try:
        latitude_ref = str(metadata['GPSLatitudeRef']).upper()
        longitude_ref = str(metadata['GPSLongitudeRef']).upper()
        if latitude_ref not in {'N', 'S'} or longitude_ref not in {'E', 'W'}:
            return ""
        latitude = dms_to_decimal(metadata['GPSLatitude'], latitude_ref)
        longitude = dms_to_decimal(metadata['GPSLongitude'], longitude_ref)
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            return ""
        return f"{abs(latitude):.4f}° {latitude_ref}, {abs(longitude):.4f}° {longitude_ref}"
    except (TypeError, ValueError, IndexError, ZeroDivisionError, OverflowError):
        return ""
    
# Helper function to convert decimal coordinates into degrees, minutes, seconds tuple format
def to_dms(value, loc):
    """
    Converts a decimal coordinate value to a tuple in degrees, minutes, and seconds (DMS) format, 
    suitable for EXIF GPS metadata.

    Parameters:
        value (float): The decimal coordinate to convert (e.g., latitude or longitude).
        loc (str): A string indicating the type of coordinate ('lat' or 'lon').

    Returns:
        tuple: A tuple containing the DMS representation as a list of (value, scale) pairs for 
               degrees, minutes, and seconds, and the location identifier (e.g., 'lat' or 'lon').
    """
    degrees = int(value)
    minutes = int((value - degrees) * 60)
    seconds = round((value - degrees - minutes / 60) * 3600, 5)
    return [(degrees, 1), (minutes, 1), (int(seconds * 100), 100)], loc

# Helper function to convert degree, minutes, seconds tuple into decimal format
def dms_to_decimal(dms, ref):
    """
    Converts a degrees, minutes, and seconds (DMS) tuple into a decimal coordinate, 
    taking into account the directional reference.

    Parameters:
        dms (list): A list of tuples representing degrees, minutes, and seconds, 
                    where each tuple is (value, scale).
        ref (str): A reference direction ('N', 'S', 'E', or 'W') to determine 
                   the sign of the decimal coordinate.

    Returns:
        float: The decimal representation of the coordinate. Negative if the 
               reference is 'S' or 'W'.
    """
    def rational(value):
        if isinstance(value, (tuple, list)) and len(value) == 2:
            numerator, denominator = value
            denominator = float(denominator)
            if denominator == 0:
                raise ZeroDivisionError
            return float(numerator) / denominator
        return float(value)

    if len(dms) != 3:
        raise ValueError("GPS coordinates must contain degrees, minutes, and seconds")
    degrees, minutes, seconds = (rational(value) for value in dms)
    if min(degrees, minutes, seconds) < 0 or minutes >= 60 or seconds >= 60:
        raise ValueError("GPS coordinate components are out of range")
    decimal = degrees + (minutes / 60.0) + (seconds / 3600.0)
    if str(ref).upper() in {'S', 'W'}:
        decimal = -decimal
    return decimal



# ---------------------------------------------------------- Cleanup Helper Functions ----------------------------------------------------------

# Helper function that will cleanup a directory by removing all files and subdirectories (Will be used on application startup and exit)
def cleanup_directory(directory: str):
    # Check if the specified directory exists
    if os.path.exists(directory):
        for filename in os.listdir(directory):
            file_path = os.path.join(directory, filename)
            try:
                # Check if it's a file or directory and remove accordingly
                if os.path.isfile(file_path):
                    os.remove(file_path)
                elif os.path.isdir(file_path):
                    shutil.rmtree(file_path)
            except Exception as exc:
                logging.getLogger("image_transformer.cleanup").warning(
                    "Directory cleanup failed event=directory_cleanup_failed error_class=%s",
                    type(exc).__name__,
                )


# ----------------------------------------------- Basic Border Helper Functions ----------------------------------------------------------

def _round_ratio_half_even(numerator: int, denominator: int) -> int:
    """Round a non-negative rational to the nearest integer, ties to even."""
    quotient, remainder = divmod(numerator, denominator)
    doubled_remainder = remainder * 2
    if doubled_remainder > denominator or (
        doubled_remainder == denominator and quotient % 2 == 1
    ):
        return quotient + 1
    return quotient


# Helper function to create a simple white border around an image given an image, desired aspect ratio, and border size
def create_simple_border(image: Image, target_aspect_ratio: tuple[int, int], border_percentage: int) -> Image:
    """
    Creates a simple white border around an image, adjusting the image size to fit a specified aspect ratio.

    Parameters:
        image (Image): A PIL Image instance to which the border will be added.
        target_aspect_ratio (tuple[int, int]): The desired aspect ratio as a tuple (width, height).
        border_percentage (int): The size of the border to be added in pixels.

    Returns:
        Image: A new PIL Image instance with the added border and adjusted size.
    """
    # EXIF transposition can create an oriented frame, so reject oversized
    # source dimensions before Pillow performs it.
    checked_size(*image.size)
    image = ImageOps.exif_transpose(image)

    img_width, img_height = image.size
    checked_size(img_width, img_height)
    ratio_width, ratio_height = target_aspect_ratio

    # Plan both expansions and the final canvas before allocating either one.
    uniform_border_size = min(img_width, img_height) * border_percentage // 200
    first_width = img_width + 2 * uniform_border_size
    first_height = img_height + 2 * uniform_border_size
    checked_size(first_width, first_height)

    # Compare ratios as integers and use exact half-even rounding for the new side.
    if first_width * ratio_height > first_height * ratio_width:
        # Too wide → pad top/bottom equally
        new_height = _round_ratio_half_even(first_width * ratio_height, ratio_width)
        padding_needed = new_height - first_height
        padding = (0, padding_needed // 2, 0, padding_needed - (padding_needed // 2))
    elif first_width * ratio_height < first_height * ratio_width:
        # Too tall → pad left/right equally
        new_width = _round_ratio_half_even(first_height * ratio_width, ratio_height)
        padding_needed = new_width - first_width
        padding = (padding_needed // 2, 0, padding_needed - (padding_needed // 2), 0)
    else:
        # Already correct aspect ratio
        padding = (0, 0, 0, 0)

    checked_size(
        first_width + padding[0] + padding[2],
        first_height + padding[1] + padding[3],
    )
    image = ImageOps.expand(image, border=uniform_border_size, fill="white")
    image = ImageOps.expand(image, border=padding, fill="white")
    return image


# ------------------------------------------------------ String utility Functions ------------------------------------------------------

# Convert a value to float or return None if it cannot be converted (Used when parsing the request)
def to_float(val):
    try:
        return float(val) if val not in (None, "", "null") else None
    except ValueError:
        return None
