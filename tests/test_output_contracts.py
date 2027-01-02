"""Independent numeric output contracts for synthetic source images."""

import base64
from fractions import Fraction
import io
import json
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np
from PIL import Image, ImageChops, ImageDraw

from application import create_app

try:
    import cv2
except ImportError:  # Full validation requires the test-only QR decoder.
    cv2 = None


CONTRACTS = json.loads(
    (Path(__file__).parent / "fixtures" / "output_contracts.json").read_text()
)


class OutputContractTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory(prefix="output-contract-tests-")
        root = Path(self.storage.name)
        self.app = create_app(
            {
                "TESTING": True,
                "TOOLKIT_JOB_STORE": str(root / "jobs"),
                "TOOLKIT_UPLOAD_ROOT": str(root / "uploads" / "jobs"),
                "TOOLKIT_PREVIEW_ROOT": str(root / "previews"),
            },
            serves_requests=False,
        )
        self.runtime = self.app.extensions["image_transformer"]
        self.client = self.app.test_client()

    def tearDown(self):
        self.runtime.close()
        self.storage.cleanup()

    @staticmethod
    def orientation_6_png():
        image = Image.new("RGB", (640, 481), (72, 96, 120))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 319, 239), fill=(34, 76, 118))
        draw.rectangle((320, 0, 639, 239), fill=(214, 178, 42))
        draw.rectangle((0, 240, 319, 480), fill=(132, 48, 146))
        draw.rectangle((320, 240, 639, 480), fill=(36, 142, 86))
        for point, color in zip(
            ((0, 0), (639, 0), (0, 480), (639, 480)),
            ((233, 10, 20), (10, 220, 30), (15, 50, 230), (240, 210, 20)),
        ):
            image.putpixel(point, color)
        exif = Image.Exif()
        exif[274] = 6
        stream = io.BytesIO()
        image.save(stream, format="PNG", exif=exif)
        return stream.getvalue()

    @staticmethod
    def alpha_palette_png():
        fixture = CONTRACTS["alpha_palette"]
        width, height = fixture["input_size"]
        groups = fixture["rgba_group_and_count"]
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        left = 0
        for red, green, blue, alpha, count in groups:
            band_width, remainder = divmod(count, height)
            if remainder:
                raise AssertionError("Palette fixture groups must fill whole-height bands.")
            image.paste(
                (red, green, blue, alpha),
                (left, 0, left + band_width, height),
            )
            left += band_width
        if left != width:
            raise AssertionError("Palette fixture bands do not fill the source width.")
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        return stream.getvalue()

    def stage_source(self, image_bytes):
        response = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(image_bytes), "synthetic.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 201, "Synthetic source registration failed.")
        return response.get_json()["source_id"]

    def await_job(self, response):
        self.assertEqual(response.status_code, 202, "Synthetic export was not accepted.")
        job = response.get_json()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status_response = self.client.get(f"/api/jobs/{job['id']}")
            self.assertEqual(status_response.status_code, 200)
            job = status_response.get_json()
            if job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.02)
        self.assertEqual(job["status"], "succeeded", "Synthetic export did not complete.")
        return job

    def decoded_artifact(self, job):
        response = self.client.get(job["image_urls"][0])
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/png")
            image_bytes = response.get_data()
        finally:
            response.close()
        with Image.open(io.BytesIO(image_bytes)) as decoded:
            decoded.load()
            return decoded.copy(), decoded.format

    def post_border(self, image_bytes=None, source_id=None, percent=25, ratio="4:5"):
        payload = {"borderSize": percent, "aspectRatio": ratio, "clientImageIds": ["border-contract"]}
        if source_id is not None:
            payload["sourceIds"] = [source_id]
        data = {"payload": json.dumps(payload)}
        if image_bytes is not None:
            data["images"] = [(io.BytesIO(image_bytes), "synthetic.png")]
        response = self.client.post(
            "/white-border", data=data, content_type="multipart/form-data"
        )
        return self.await_job(response)

    def post_metadata(
        self,
        image_bytes=None,
        source_id=None,
        show_gps=True,
        style="card",
        theme="linen-light",
    ):
        payload = {
            "latitude": "0",
            "longitude": "0",
            "photoName": "Synthetic output contract",
            "aspectRatio": "Default",
            "overlayStyle": style,
            "themeTone": theme,
            "showGpsCoordinates": show_gps,
            "showColorStrip": False,
        }
        if source_id is not None:
            payload["sourceId"] = source_id
        data = {"payload": json.dumps(payload)}
        if image_bytes is not None:
            data["image"] = (io.BytesIO(image_bytes), "synthetic.png")
        response = self.client.post(
            "/process-image", data=data, content_type="multipart/form-data"
        )
        return self.await_job(response)

    def post_palette(self, image_bytes=None, source_id=None):
        data = {"num_colors": "3", "clientImageId": "palette-contract"}
        if image_bytes is not None:
            data["image"] = (io.BytesIO(image_bytes), "synthetic.png")
        if source_id is not None:
            data["source_id"] = source_id
        response = self.client.post(
            "/api/palette", data=data, content_type="multipart/form-data"
        )
        self.assertEqual(response.status_code, 200, "Synthetic palette export failed.")
        job = response.get_json()
        self.assertEqual(job["status"], "succeeded")
        return job

    @staticmethod
    def palette_samples(job):
        samples = {}
        for item in job["palette"]:
            rgb = tuple(bytes.fromhex(item["hex"][1:]))
            samples[rgb] = item["frequency"]
        return samples

    def assert_palette_contract(self, job, decoded, image_format):
        expected = {
            tuple(sample[:3]): float(Fraction(sample[3], sample[4]))
            for sample in CONTRACTS["alpha_palette"]["expected_rgb_fraction"]
        }
        expected_order = [
            tuple(sample[:3])
            for sample in CONTRACTS["alpha_palette"]["expected_rgb_fraction"]
        ]
        actual = self.palette_samples(job)
        self.assertEqual(set(actual), set(expected))
        actual_order = [
            tuple(bytes.fromhex(item["hex"][1:])) for item in job["palette"]
        ]
        self.assertEqual(actual_order, expected_order)
        for rgb, frequency in expected.items():
            self.assertAlmostEqual(actual[rgb], frequency, places=12)
        self.assertEqual(image_format, "PNG")
        self.assertEqual(
            list(decoded.size), CONTRACTS["alpha_palette"]["output_size"]
        )
        tile_width, tile_height = CONTRACTS["alpha_palette"]["tile_size"]
        for index, center in enumerate(CONTRACTS["alpha_palette"]["tile_centers"]):
            self.assertEqual(center, [tile_width // 2 + index * tile_width, tile_height // 2])
            self.assertEqual(
                decoded.convert("RGB").getpixel(tuple(center)),
                tuple(bytes.fromhex(job["palette"][index]["hex"][1:])),
            )

    def test_direct_and_staged_border_exports_keep_orientation_and_corner_pixels(self):
        fixture = CONTRACTS["orientation_6_rgb"]
        image_bytes = self.orientation_6_png()
        with Image.open(io.BytesIO(image_bytes)) as source:
            self.assertEqual(list(source.size), fixture["raw_size"])
            self.assertEqual(source.getexif().get(274), 6)

        direct = self.post_border(image_bytes=image_bytes)
        source_id = self.stage_source(image_bytes)
        staged = self.post_border(source_id=source_id)
        direct_image, direct_format = self.decoded_artifact(direct)
        staged_image, staged_format = self.decoded_artifact(staged)
        self.assertEqual((direct_format, staged_format), ("PNG", "PNG"))
        self.assertEqual(list(direct_image.size), fixture["border_size"])
        self.assertEqual(list(staged_image.size), fixture["border_size"])
        x, y = fixture["border_photo_origin"]
        w, h = fixture["oriented_size"]
        coords = ((x, y), (x + w - 1, y), (x, y + h - 1), (x + w - 1, y + h - 1))
        for position, expected in zip(coords, fixture["oriented_corner_rgb"]):
            self.assertEqual(direct_image.convert("RGB").getpixel(position), tuple(expected))
        self.assertEqual(direct_image.convert("RGB").getpixel((0, 0)), (255, 255, 255))
        self.assertIsNone(ImageChops.difference(direct_image, staged_image).getbbox())

    def test_29_percent_square_border_matches_preview_geometry(self):
        fixture = CONTRACTS["border_29_percent_square"]
        image = Image.new("RGB", tuple(fixture["source_size"]), (90, 120, 150))
        image.putpixel((0, 0), (255, 0, 0))
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        job = self.post_border(
            image_bytes=stream.getvalue(),
            percent=fixture["border_percent"],
            ratio="1:1",
        )
        decoded, _ = self.decoded_artifact(job)
        self.assertEqual(list(decoded.size), fixture["output_size"])
        x, y, width, height = fixture["photo_bounds"]
        self.assertEqual(decoded.convert("RGB").getpixel((x, y)), (255, 0, 0))
        self.assertIsNone(
            ImageChops.difference(
                decoded.convert("RGB").crop((x, y, x + width, y + height)), image
            ).getbbox(),
            "The corrected export keeps every source pixel at the browser's photo bounds.",
        )
        self.assertEqual(decoded.convert("RGB").getpixel((0, 0)), (255, 255, 255))

    def test_direct_and_staged_card_exports_protect_the_gps_only_line(self):
        fixture = CONTRACTS["orientation_6_rgb"]
        image_bytes = self.orientation_6_png()
        source_id = self.stage_source(image_bytes)
        themes = ("linen-light", "slate-dark")
        for theme_index, theme in enumerate(themes):
            with self.subTest(theme=theme):
                direct = self.post_metadata(image_bytes=image_bytes, theme=theme)
                staged = self.post_metadata(source_id=source_id, theme=theme)
                hidden = self.post_metadata(
                    image_bytes=image_bytes, show_gps=False, theme=theme
                )
                visible_image, visible_format = self.decoded_artifact(direct)
                staged_image, staged_format = self.decoded_artifact(staged)
                hidden_image, hidden_format = self.decoded_artifact(hidden)
                self.assertEqual(
                    (visible_format, staged_format, hidden_format),
                    ("PNG", "PNG", "PNG"),
                )
                self.assertEqual(list(visible_image.size), fixture["card_size"])
                self.assertEqual(list(staged_image.size), fixture["card_size"])
                self.assertEqual(
                    visible_image.convert("RGB").getpixel((0, 0)),
                    tuple(fixture["card_theme_background_rgb"][theme_index]),
                )
                self.assertIsNone(
                    ImageChops.difference(visible_image, staged_image).getbbox()
                )

                x, y = fixture["card_photo_origin"]
                w, h = fixture["oriented_size"]
                coords = (
                    (x, y),
                    (x + w - 1, y),
                    (x, y + h - 1),
                    (x + w - 1, y + h - 1),
                )
                for position, expected in zip(coords, fixture["oriented_corner_rgb"]):
                    self.assertEqual(
                        visible_image.convert("RGB").getpixel(position), tuple(expected)
                    )

                changed = ImageChops.difference(visible_image, hidden_image).getbbox()
                self.assertIsNotNone(changed, "The GPS-only Card line was not rendered.")
                left, top, right, bottom = fixture["card_gps_safe_bounds"]
                self.assertGreaterEqual(changed[0], left)
                self.assertGreaterEqual(changed[1], top)
                self.assertLessEqual(changed[2], right)
                self.assertLessEqual(changed[3], bottom)
                self.assertGreaterEqual(
                    changed[2] - changed[0], fixture["card_gps_min_text_width"]
                )

    def test_direct_and_staged_original_keep_native_photo_and_header_bounds(self):
        fixture = CONTRACTS["orientation_6_rgb"]
        image_bytes = self.orientation_6_png()
        direct = self.post_metadata(image_bytes=image_bytes, style="original")
        source_id = self.stage_source(image_bytes)
        staged = self.post_metadata(source_id=source_id, style="original")
        direct_image, direct_format = self.decoded_artifact(direct)
        staged_image, staged_format = self.decoded_artifact(staged)
        self.assertEqual((direct_format, staged_format), ("PNG", "PNG"))
        self.assertEqual(list(direct_image.size), fixture["original_size"])
        self.assertEqual(list(staged_image.size), fixture["original_size"])
        self.assertIsNone(ImageChops.difference(direct_image, staged_image).getbbox())

        x, y = fixture["original_photo_origin"]
        w, h = fixture["oriented_size"]
        coords = ((x, y), (x + w - 1, y), (x, y + h - 1), (x + w - 1, y + h - 1))
        for position, expected in zip(coords, fixture["oriented_corner_rgb"]):
            self.assertEqual(direct_image.convert("RGB").getpixel(position), tuple(expected))

        left, top, right, bottom = fixture["original_text_safe_bounds"]
        header = direct_image.convert("RGB").crop((left, top, right, bottom))
        header_background = Image.new("RGB", header.size, header.getpixel((0, 0)))
        self.assertIsNotNone(
            ImageChops.difference(header, header_background).getbbox(),
            "The Original text region is unexpectedly blank.",
        )

    def test_direct_and_staged_palette_exports_match_equal_and_low_alpha_samples(self):
        image_bytes = self.alpha_palette_png()
        direct = self.post_palette(image_bytes=image_bytes)
        source_id = self.stage_source(image_bytes)
        staged = self.post_palette(source_id=source_id)
        direct_image, direct_format = self.decoded_artifact(direct)
        staged_image, staged_format = self.decoded_artifact(staged)
        self.assert_palette_contract(direct, direct_image, direct_format)
        self.assert_palette_contract(staged, staged_image, staged_format)
        self.assertEqual(direct["palette"], staged["palette"])
        self.assertIsNone(ImageChops.difference(direct_image, staged_image).getbbox())

    @staticmethod
    def qr_image(payload):
        data_url = payload["image_data_url"]
        image_bytes = base64.b64decode(data_url.split(",", 1)[1])
        with Image.open(io.BytesIO(image_bytes)) as decoded:
            decoded.load()
            return image_bytes, decoded.copy(), decoded.format

    def assert_qr_contract(self, payload, image_bytes, image, image_format, expected_url):
        fixture = CONTRACTS["qr_geometry"]
        self.assertEqual(payload["url"], expected_url)
        self.assertEqual(payload["mime_type"], "image/png")
        self.assertEqual(image_format, "PNG")
        self.assertEqual(list(image.size), [fixture["dimension_px"]] * 2)
        self.assertEqual((image.width, image.height), (payload["width"], payload["height"]))
        background = tuple(bytes.fromhex(payload["background"][1:]))
        foreground = tuple(bytes.fromhex(payload["foreground"][1:]))
        quiet = fixture["quiet_zone_px"]
        dimension = fixture["dimension_px"]
        for box in (
            (0, 0, dimension, quiet),
            (0, dimension - quiet, dimension, dimension),
            (0, 0, quiet, dimension),
            (dimension - quiet, 0, dimension, dimension),
        ):
            self.assertIsNone(
                ImageChops.difference(
                    image.crop(box).convert("RGB"),
                    Image.new("RGB", image.crop(box).size, background),
                ).getbbox()
            )
        self.assertEqual(
            image.convert("RGB").getpixel(tuple(fixture["first_finder_module_center"])),
            foreground,
        )
        quiet_modules = fixture["quiet_zone_modules"]
        module_size = fixture["module_size_px"]
        self.assertEqual(
            fixture["dimension_px"],
            (fixture["module_count"] + quiet_modules * 2) * module_size,
        )
        self.assertEqual(
            fixture["dimension_px"] - quiet * 2,
            fixture["module_count"] * module_size,
        )
        for row in range(fixture["module_count"]):
            for column in range(fixture["module_count"]):
                x = quiet + column * module_size
                y = quiet + row * module_size
                module = image.crop((x, y, x + module_size, y + module_size)).convert("RGB")
                self.assertEqual(len(module.getcolors(maxcolors=2)), 1)
                self.assertIn(module.getpixel((module_size // 2, module_size // 2)), (foreground, background))
        self.assert_qr_decodes(image_bytes, expected_url)

    def assert_qr_decodes(self, image_bytes, expected_url):
        with self.subTest(qr_scan=expected_url):
            if cv2 is None:
                self.skipTest("OpenCV is unavailable; QR scan assertion was skipped.")
            matrix = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
            decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(matrix)
            self.assertEqual(decoded, expected_url)

    def test_direct_and_staged_qr_exports_decode_and_match_fixed_module_geometry(self):
        expected_url = "https://example.com/output-contract"
        reference = self.alpha_palette_png()
        direct_response = self.client.post(
            "/api/qr-code",
            data={
                "url": expected_url,
                "reference_image": (io.BytesIO(reference), "synthetic.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(direct_response.status_code, 200)
        direct_payload = direct_response.get_json()
        direct_bytes, direct_image, direct_format = self.qr_image(direct_payload)
        self.assert_qr_contract(direct_payload, direct_bytes, direct_image, direct_format, expected_url)

        source_id = self.stage_source(reference)
        staged_response = self.client.post(
            "/api/qr-code",
            data={"url": expected_url, "reference_source_id": source_id},
            content_type="multipart/form-data",
        )
        self.assertEqual(staged_response.status_code, 200)
        staged_payload = staged_response.get_json()
        staged_bytes, staged_image, staged_format = self.qr_image(staged_payload)
        self.assert_qr_contract(staged_payload, staged_bytes, staged_image, staged_format, expected_url)
        self.assertEqual(direct_bytes, staged_bytes)

        jpeg_response = self.client.post(
            "/api/qr-code",
            data={
                "url": expected_url,
                "foreground": "#000000",
                "background": "#FFFFFF",
                "format": "jpeg",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(jpeg_response.status_code, 200)
        jpeg_payload = jpeg_response.get_json()
        jpeg_bytes, jpeg_image, jpeg_format = self.qr_image(jpeg_payload)
        self.assertEqual(jpeg_payload["mime_type"], "image/jpeg")
        self.assertEqual(jpeg_format, "JPEG")
        self.assert_qr_decodes(jpeg_bytes, expected_url)


if __name__ == "__main__":
    unittest.main()
