import tempfile
import unittest
from pathlib import Path
import json

import piexif
from PIL import Image, ImageChops, ImageOps
from PIL.TiffImagePlugin import IFDRational

from processing_scripts.helpers import (
    adjust_line_font, create_simple_border, format_shutter_speed,
    generate_metadata_image, get_image_metadata,
)


BORDER_GEOMETRY = json.loads(
    (Path(__file__).parent / "fixtures" / "border_geometry.json").read_text()
)["vectors"]


class TestMetadataHelpers(unittest.TestCase):
    def test_border_geometry_matches_shared_vectors_without_resampling(self):
        for vector in BORDER_GEOMETRY:
            with self.subTest(vector=vector["name"]):
                raw_width, raw_height = vector["source_size"]
                source = Image.new("RGB", (raw_width, raw_height))
                for y in range(raw_height):
                    for x in range(raw_width):
                        source.putpixel((x, y), (x * 11 % 256, y * 13 % 256, (x + y) * 7 % 256))
                source.putpixel((0, 0), (255, 0, 0))
                if "exif_orientation" in vector:
                    exif = Image.Exif()
                    exif[274] = vector["exif_orientation"]
                    source.info["exif"] = exif.tobytes()

                oriented = ImageOps.exif_transpose(source)
                self.assertEqual(list(oriented.size), vector["oriented_size"])
                result = create_simple_border(
                    source,
                    tuple(vector["resolved_ratio"]),
                    vector["border_percent"],
                )

                self.assertEqual(list(result.size), vector["output_size"])
                x, y, width, height = vector["photo_bounds"]
                self.assertIsNone(
                    ImageChops.difference(
                        result.crop((x, y, x + width, y + height)), oriented
                    ).getbbox(),
                    "Border output must preserve every oriented source pixel.",
                )
                self.assertEqual(
                    result.getpixel((x + vector["corner_in_source"][0], y + vector["corner_in_source"][1])),
                    (255, 0, 0),
                    "The colored corner stays at the declared photo offset.",
                )
                expected_bounds = (x, y, x + width, y + height)
                actual_bounds = ImageChops.difference(
                    result, Image.new("RGB", result.size, "white")
                ).getbbox()
                self.assertEqual(actual_bounds, expected_bounds, "Every pixel outside the photo is white.")

    def test_border_padding_geometry_matches_reference_rounding(self):
        source = Image.new("RGB", (16, 12), "#667788")
        source.putpixel((0, 0), (255, 0, 0))
        cases = [
            ((4, 3), 50, (24, 18), (4, 3)),
            ((4, 5), 50, (22, 28), (3, 8)),
            ((1, 1), 50, (22, 22), (3, 5)),
            ((2, 3), 25, (18, 27), (1, 7)),
        ]
        for ratio, border, expected_size, expected_offset in cases:
            with self.subTest(ratio=ratio, border=border):
                result = create_simple_border(source, ratio, border)
                self.assertEqual(result.size, expected_size)
                self.assertEqual(result.getpixel(expected_offset), (255, 0, 0))
                self.assertEqual(result.getpixel((0, 0)), (255, 255, 255))
                self.assertEqual(ImageChops.difference(result, Image.new("RGB", result.size, "white")).getbbox(),
                                 (*expected_offset, expected_offset[0] + source.width, expected_offset[1] + source.height))

    def test_border_padding_geometry_matches_odd_dimensions(self):
        source = Image.new("RGB", (17, 13), "#667788")
        source.putpixel((0, 0), (255, 0, 0))
        cases = [
            ((17, 13), 50, (25, 19), (4, 3)),
            ((4, 5), 50, (23, 29), (3, 8)),
            ((1, 1), 50, (23, 23), (3, 5)),
            ((2, 3), 25, (19, 28), (1, 7)),
        ]
        for ratio, border, expected_size, expected_offset in cases:
            with self.subTest(ratio=ratio, border=border):
                result = create_simple_border(source, ratio, border)
                self.assertEqual(result.size, expected_size)
                self.assertEqual(result.getpixel(expected_offset), (255, 0, 0))
                self.assertEqual(result.getpixel((0, 0)), (255, 255, 255))
                self.assertEqual(ImageChops.difference(result, Image.new("RGB", result.size, "white")).getbbox(),
                                 (*expected_offset, expected_offset[0] + source.width, expected_offset[1] + source.height))

    def test_reads_nested_camera_capture_exif(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "camera.jpg"
            exif = {
                "0th": {piexif.ImageIFD.Make: b"Example", piexif.ImageIFD.Model: b"Body"},
                "Exif": {
                    piexif.ExifIFD.ExposureTime: (1, 125),
                    piexif.ExifIFD.FNumber: (28, 10),
                    piexif.ExifIFD.ISOSpeedRatings: 400,
                    piexif.ExifIFD.LensModel: b"Prime 50mm",
                    piexif.ExifIFD.DateTimeOriginal: b"2025:01:02 03:04:05",
                },
                "GPS": {},
                "1st": {},
                "thumbnail": None,
            }
            Image.new("RGB", (320, 240), "white").save(path, exif=piexif.dump(exif))

            metadata = get_image_metadata(str(path))

        self.assertEqual(metadata["Make"], "Example")
        self.assertEqual(metadata["Model"], "Body")
        self.assertEqual(float(metadata["ExposureTime"]), 1 / 125)
        self.assertEqual(metadata["FNumber"], 2.8)
        self.assertEqual(metadata["ISOSpeedRatings"], 400)
        self.assertEqual(metadata["LensModel"], "Prime 50mm")
        self.assertEqual(metadata["DateTimeOriginal"], "2025:01:02 03:04:05")
        self.assertEqual(metadata["ShutterSpeedValue"], "1/125")

    def test_shutter_speed_labels_preserve_nearest_standard_values(self):
        cases = (
            (1.6, "1.6"),
            (2.5, "2.5"),
            (0.625, "1/1.6"),
            (1 / 125, "1/125"),
            (1 / 60, "1/60"),
            (1 / 30, "1/30"),
            (1 / 8000, "1/8000"),
            (1 / 2.5, "1/2.5"),
            (1, "1"),
            (2, "2"),
            (1.58, "1.6"),
            (2.48, "2.5"),
        )
        for exposure, expected in cases:
            with self.subTest(exposure=exposure):
                self.assertEqual(format_shutter_speed(exposure), expected)

    def test_invalid_shutter_speed_values_are_omitted(self):
        for exposure in (
            None, (1, 0), IFDRational(1, 0), 0, -1, float("nan"), float("inf"),
            10**400, "invalid",
        ):
            with self.subTest(exposure=exposure):
                self.assertEqual(format_shutter_speed(exposure), "")

    def test_fractional_shutter_speed_labels_from_real_exif_rationals(self):
        cases = ((8, 5, "1.6"), (5, 2, "2.5"), (5, 8, "1/1.6"), (1, 125, "1/125"))
        with tempfile.TemporaryDirectory() as folder:
            for numerator, denominator, expected in cases:
                path = Path(folder) / f"exposure-{numerator}-{denominator}.jpg"
                exif = {
                    "0th": {},
                    "Exif": {piexif.ExifIFD.ExposureTime: (numerator, denominator)},
                    "GPS": {},
                    "1st": {},
                    "thumbnail": None,
                }
                Image.new("RGB", (80, 60), "white").save(path, exif=piexif.dump(exif))
                with self.subTest(exposure=(numerator, denominator)):
                    metadata = get_image_metadata(str(path))
                    self.assertEqual(metadata["ShutterSpeedValue"], expected)

    def test_missing_exposure_time_has_no_shutter_speed_label(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "without-exposure.jpg"
            Image.new("RGB", (80, 60), "white").save(path)

            metadata = get_image_metadata(str(path))

        self.assertIsNone(metadata["ShutterSpeedValue"])

    def test_long_text_on_small_images_and_minimum_font_do_not_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            font = str(Path(__file__).resolve().parents[1] / "fonts" / "timesbd.ttf")
            size, scale = adjust_line_font("w" * 120, "w" * 80, font, 10, 300)
            self.assertEqual(size, 10)
            self.assertEqual(scale, 1.0)

            image = generate_metadata_image({}, 300, 200, "w" * 120)
            self.assertGreaterEqual(image.width, 300)
            self.assertGreaterEqual(image.height, 1)


if __name__ == "__main__":
    unittest.main()
