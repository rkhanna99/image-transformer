import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps

from application import create_app
from services.image_intake import (
    ImageIntakeInvalid,
    ImageIntakeTooLarge,
    inspect_image,
)


def image_bytes(image_format="PNG", size=(24, 16)):
    image = Image.new("RGB", size, (27, 91, 173))
    output = io.BytesIO()
    image.save(output, format=image_format)
    return output.getvalue()


def oriented_image_bytes(image_format, orientation):
    image = Image.new("RGB", (24, 16), "white")
    colors = ((220, 20, 20), (20, 190, 20), (20, 20, 220), (210, 190, 20))
    image.paste(colors[0], (0, 0, 12, 8))
    image.paste(colors[1], (12, 0, 24, 8))
    image.paste(colors[2], (0, 8, 12, 16))
    image.paste(colors[3], (12, 8, 24, 16))
    exif = Image.Exif()
    exif[274] = orientation
    output = io.BytesIO()
    image.save(output, format=image_format, exif=exif)
    return output.getvalue()


def corner_colors(contents):
    with Image.open(io.BytesIO(contents)) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        points = ((4, 4), (image.width - 4, 4),
                  (4, image.height - 4), (image.width - 4, image.height - 4))
        samples = tuple(image.getpixel(point) for point in points)
    palette = ((220, 20, 20), (20, 190, 20), (20, 20, 220), (210, 190, 20))
    return tuple(
        min(
            range(len(palette)),
            key=lambda index: sum(
                (sample[channel] - palette[index][channel]) ** 2
                for channel in range(3)
            ),
        )
        for sample in samples
    )


class ImageIntakeTests(unittest.TestCase):
    def test_supported_formats_have_decoded_format_suffix_and_oriented_dimensions(self):
        formats = {
            "AVIF": ".avif",
            "JPEG": ".jpg",
            "PNG": ".png",
            "WEBP": ".webp",
            "TIFF": ".tif",
            "BMP": ".bmp",
            "GIF": ".gif",
        }
        Image.init()
        for image_format, suffix in formats.items():
            if image_format not in Image.OPEN or image_format not in Image.SAVE:
                continue
            with self.subTest(image_format=image_format):
                stream = io.BytesIO(image_bytes(image_format))
                inspection = inspect_image(stream, f"photo{suffix}")
                self.assertEqual(inspection.image_format, image_format)
                self.assertEqual((inspection.width, inspection.height), (24, 16))
                self.assertEqual(inspection.suffix, suffix)
                self.assertEqual(stream.tell(), 0)

    def test_extensionless_and_mismatched_names_follow_the_decoded_format(self):
        for filename in ("photo", "photo.jpg", "../unsafe/photo.png"):
            with self.subTest(filename=filename):
                inspection = inspect_image(io.BytesIO(image_bytes()), filename)
                self.assertEqual(inspection.suffix, ".png")
                self.assertLessEqual(len(inspection.safe_filename), 180)
                self.assertNotIn("/", inspection.safe_filename)
                self.assertNotIn("\\", inspection.safe_filename)
        long_name = inspect_image(io.BytesIO(image_bytes()), "x" * 300 + ".png")
        self.assertEqual(len(long_name.safe_filename), 180)
        self.assertEqual(long_name.suffix, ".png")

    def test_pillow_decoder_without_an_enabled_output_contract_is_rejected(self):
        inspection_stream = io.BytesIO()
        Image.new("RGB", (8, 6), "green").save(inspection_stream, format="PPM")
        with self.assertRaises(ImageIntakeInvalid):
            inspect_image(io.BytesIO(inspection_stream.getvalue()), "photo.ppm")

    def test_inspection_rejects_bad_truncated_and_oversized_data_and_rewinds(self):
        malformed = io.BytesIO(b"not an image")
        with self.assertRaises(ImageIntakeInvalid):
            inspect_image(malformed, "bad.png")
        self.assertEqual(malformed.tell(), 0)

        truncated = io.BytesIO(image_bytes()[:-12])
        with self.assertRaises(ImageIntakeInvalid):
            inspect_image(truncated, "truncated.png")

        oversized = io.BytesIO(image_bytes())
        with self.assertRaises(ImageIntakeTooLarge) as caught:
            inspect_image(oversized, "large.png", max_bytes=10)
        self.assertEqual(caught.exception.limit_kind, "bytes")
        self.assertEqual(oversized.tell(), 0)

        oversized_pixels = io.BytesIO(image_bytes(size=(24, 16)))
        with self.assertRaises(ImageIntakeTooLarge) as caught:
            inspect_image(oversized_pixels, "large.png", max_pixels=100)
        self.assertEqual(caught.exception.limit_kind, "pixels")
        self.assertEqual(oversized_pixels.tell(), 0)

        Image.init()
        formats = [("JPEG", 2), ("PNG", 12), ("TIFF", 12),
                   ("WEBP", 12), ("BMP", 12), ("GIF", 12)]
        if "AVIF" in Image.OPEN and "AVIF" in Image.SAVE:
            formats.append(("AVIF", 12))
        for image_format, trim in formats:
            with self.subTest(truncated_format=image_format):
                truncated = io.BytesIO(image_bytes(image_format)[:-trim])
                with self.assertRaises(ImageIntakeInvalid):
                    inspect_image(truncated, f"truncated.{image_format.lower()}")

    def test_pillow_warning_threshold_is_an_effective_pixel_limit(self):
        with patch("services.image_intake.Image.MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(ImageIntakeTooLarge) as caught:
                inspect_image(
                    io.BytesIO(image_bytes(size=(24, 16))),
                    "large.png",
                    max_pixels=1000,
                )
        self.assertEqual(caught.exception.limit_kind, "pixels")
        self.assertIn("100 pixels", str(caught.exception))

    def test_exif_orientation_is_applied_to_inspected_dimensions(self):
        for image_format, suffix in (("JPEG", "jpg"), ("TIFF", "tiff")):
            for orientation in (6, 8):
                with self.subTest(format=image_format, orientation=orientation):
                    inspection = inspect_image(
                        io.BytesIO(oriented_image_bytes(image_format, orientation)),
                        f"rotated.{suffix}",
                    )
                    self.assertEqual((inspection.width, inspection.height), (16, 24))

    def test_rotated_jpeg_and_tiff_source_display_and_exports_are_oriented(self):
        expected_corners = {6: (2, 0, 3, 1), 8: (1, 3, 0, 2)}
        for image_format, suffix in (("JPEG", "jpg"), ("TIFF", "tiff")):
            for orientation, expected in expected_corners.items():
                with self.subTest(format=image_format, orientation=orientation):
                    contents = oriented_image_bytes(image_format, orientation)
                    staged = self.client.post(
                        "/api/preview-sources",
                        data={"image": (io.BytesIO(contents), f"rotated.{suffix}")},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(staged.status_code, 201, staged.get_data(as_text=True))
                    source = staged.get_json()
                    self.assertEqual((source["width"], source["height"]), (16, 24))

                    display = self.client.get(source["display_url"])
                    try:
                        display_bytes = display.data
                        with Image.open(io.BytesIO(display_bytes)) as image:
                            self.assertEqual(image.size, (16, 24))
                    finally:
                        display.close()
                    self.assertEqual(corner_colors(display_bytes), expected)

                    staged_job = self.submit_border({
                        "borderSize": 0,
                        "aspectRatio": "Default",
                        "sourceIds": [source["source_id"]],
                    })
                    staged_output = self.client.get(staged_job["image_urls"][0])
                    try:
                        staged_bytes = staged_output.data
                        with Image.open(io.BytesIO(staged_bytes)) as image:
                            self.assertEqual(image.size, (16, 24))
                    finally:
                        staged_output.close()
                    self.assertEqual(corner_colors(staged_bytes), expected)

                    direct_job = self.submit_border(
                        {"borderSize": 0, "aspectRatio": "Default"},
                        f"rotated.{suffix}",
                        contents,
                    )
                    direct_output = self.client.get(direct_job["image_urls"][0])
                    try:
                        direct_bytes = direct_output.data
                        with Image.open(io.BytesIO(direct_bytes)) as image:
                            self.assertEqual(image.size, (16, 24))
                    finally:
                        direct_output.close()
                    self.assertEqual(corner_colors(direct_bytes), expected)

    def test_truncated_jpeg_with_embedded_thumbnail_marker_is_rejected(self):
        image = Image.new("RGB", (80, 50), "blue")
        output = io.BytesIO()
        image.save(output, format="JPEG", comment=b"thumbnail bytes \xff\xd9 and more")
        complete = output.getvalue()
        inspect_image(io.BytesIO(complete), "complete.jpg")
        with self.assertRaises(ImageIntakeInvalid):
            inspect_image(io.BytesIO(complete[:-2]), "truncated.jpg")

    def test_direct_and_staged_border_preserve_alpha_pixels(self):
        image = Image.new("RGBA", (24, 16), (27, 91, 173, 0))
        image.putpixel((8, 7), (27, 91, 173, 255))
        output = io.BytesIO()
        image.save(output, format="PNG")
        contents = output.getvalue()
        for source_kind in ("direct", "staged"):
            with self.subTest(source=source_kind):
                payload = {"borderSize": 0, "aspectRatio": "Default"}
                if source_kind == "staged":
                    staged = self.client.post(
                        "/api/preview-sources",
                        data={"image": (io.BytesIO(contents), "alpha.png")},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(staged.status_code, 201, staged.get_data(as_text=True))
                    payload["sourceIds"] = [staged.get_json()["source_id"]]
                    job = self.submit_border(payload)
                else:
                    job = self.submit_border(payload, "alpha.png", contents)
                response = self.client.get(job["image_urls"][0])
                try:
                    with Image.open(io.BytesIO(response.data)) as rendered:
                        self.assertEqual(rendered.format, "PNG")
                        self.assertEqual(rendered.mode, "RGBA")
                        self.assertEqual(rendered.getchannel("A").getextrema(), (0, 255))
                finally:
                    response.close()

    def setUp(self):
        self.storage = tempfile.TemporaryDirectory(prefix="image-intake-tests-")
        root = Path(self.storage.name)
        self.app = create_app({
            "TESTING": True,
            "TOOLKIT_JOB_STORE": str(root / "jobs"),
            "TOOLKIT_UPLOAD_ROOT": str(root / "artifacts"),
            "TOOLKIT_PREVIEW_ROOT": str(root / "previews"),
        }, serves_requests=False)
        self.runtime = self.app.extensions["image_transformer"]
        self.client = self.app.test_client()

    def new_client(self, name, **limits):
        root = Path(self.storage.name) / name
        root.mkdir(parents=True, exist_ok=True)
        settings = {
            "TESTING": True,
            "TOOLKIT_JOB_STORE": str(root / "jobs"),
            "TOOLKIT_UPLOAD_ROOT": str(root / "artifacts"),
            "TOOLKIT_PREVIEW_ROOT": str(root / "previews"),
        }
        settings.update(limits)
        app = create_app(settings, serves_requests=False)
        runtime = app.extensions["image_transformer"]
        self.addCleanup(runtime.close, wait=True, clear_artifacts=True)
        return app, runtime, app.test_client()

    def tearDown(self):
        self.runtime.close(wait=True, clear_artifacts=True)
        self.storage.cleanup()

    def wait_for_job(self, job_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.client.get(f"/api/jobs/{job_id}").get_json()
            if job["status"] in {"succeeded", "failed"}:
                return job
            time.sleep(0.01)
        self.fail("job did not finish")

    def submit_border(self, payload, filename=None, contents=None):
        form = {"payload": json.dumps(payload)}
        if filename is not None:
            form["images"] = (io.BytesIO(contents), filename)
        response = self.client.post("/white-border", data=form, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 202, response.get_data(as_text=True))
        return self.wait_for_job(response.get_json()["id"])

    def output_format(self, job):
        self.assertEqual(job["status"], "succeeded", job.get("error"))
        response = self.client.get(job["image_urls"][0])
        try:
            with Image.open(io.BytesIO(response.data)) as image:
                return image.format
        finally:
            response.close()

    def test_direct_and_staged_jobs_preserve_supported_format_encoders(self):
        formats = (("JPEG", "photo.jpg"), ("PNG", "photo.png"),
                   ("WEBP", "photo.webp"), ("TIFF", "photo.tiff"),
                   ("BMP", "photo.bmp"), ("GIF", "photo.gif"))
        for image_format, filename in formats:
            with self.subTest(image_format=image_format, source="direct"):
                job = self.submit_border(
                    {"borderSize": 0, "aspectRatio": "Default", "clientImageIds": ["direct"]},
                    filename,
                    image_bytes(image_format),
                )
                self.assertEqual(self.output_format(job), image_format)
            with self.subTest(image_format=image_format, source="staged"):
                staged = self.client.post(
                    "/api/preview-sources",
                    data={"image": (io.BytesIO(image_bytes(image_format)), filename)},
                    content_type="multipart/form-data",
                )
                self.assertEqual(staged.status_code, 201, staged.get_data(as_text=True))
                job = self.submit_border({
                    "borderSize": 0,
                    "aspectRatio": "Default",
                    "sourceIds": [staged.get_json()["source_id"]],
                })
                self.assertEqual(self.output_format(job), image_format)

    def test_avif_direct_and_staged_jobs_when_codec_is_available(self):
        Image.init()
        if "AVIF" not in Image.OPEN or "AVIF" not in Image.SAVE:
            self.skipTest("Pillow AVIF decoder and encoder are unavailable")
        for source_kind in ("direct", "staged"):
            with self.subTest(source=source_kind):
                payload = {"borderSize": 0, "aspectRatio": "Default"}
                if source_kind == "staged":
                    staged = self.client.post(
                        "/api/preview-sources",
                        data={"image": (io.BytesIO(image_bytes("AVIF")), "photo.avif")},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(staged.status_code, 201, staged.get_data(as_text=True))
                    payload["sourceIds"] = [staged.get_json()["source_id"]]
                    job = self.submit_border(payload)
                else:
                    job = self.submit_border(payload, "photo.avif", image_bytes("AVIF"))
                self.assertEqual(self.output_format(job), "AVIF")

    def test_direct_extensionless_and_mismatched_pngs_encode_as_png(self):
        for filename in ("extensionless", "mismatched.jpg"):
            with self.subTest(filename=filename):
                direct = self.submit_border(
                    {"borderSize": 0, "aspectRatio": "Default"}, filename, image_bytes()
                )
                self.assertEqual(self.output_format(direct), "PNG")

        staged = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(image_bytes()), "extensionless")},
            content_type="multipart/form-data",
        )
        self.assertEqual(staged.status_code, 201)
        job = self.submit_border({
            "borderSize": 0,
            "aspectRatio": "Default",
            "sourceIds": [staged.get_json()["source_id"]],
        })
        self.assertEqual(self.output_format(job), "PNG")

    def test_extensionless_png_metadata_direct_and_staged_encodes_as_png(self):
        contents = image_bytes()
        direct = self.client.post(
            "/process-image",
            data={
                "payload": json.dumps({
                    "latitude": "12.5",
                    "longitude": "45.6",
                    "showColorStrip": False,
                }),
                "image": (io.BytesIO(contents), "extensionless"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(direct.status_code, 202, direct.get_data(as_text=True))
        self.assertEqual(self.output_format(self.wait_for_job(direct.get_json()["id"])), "PNG")

        staged = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(contents), "extensionless")},
            content_type="multipart/form-data",
        )
        self.assertEqual(staged.status_code, 201, staged.get_data(as_text=True))
        queued = self.client.post(
            "/process-image",
            data={
                "payload": json.dumps({
                    "latitude": "12.5",
                    "longitude": "45.6",
                    "showColorStrip": False,
                    "sourceId": staged.get_json()["source_id"],
                }),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(queued.status_code, 202, queued.get_data(as_text=True))
        self.assertEqual(self.output_format(self.wait_for_job(queued.get_json()["id"])), "PNG")

    def test_invalid_member_in_mixed_batch_is_rejected_before_job_creation(self):
        data = {
            "images": [
                (io.BytesIO(image_bytes()), "valid.png"),
                (io.BytesIO(b"not an image"), "bad.png"),
            ],
            "payload": json.dumps({"borderSize": 0, "aspectRatio": "Default"}),
        }
        with patch.object(self.runtime.job_store, "create_job", wraps=self.runtime.job_store.create_job) as create_job:
            response = self.client.post("/white-border", data=data, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)
        create_job.assert_not_called()

    def test_single_metadata_and_metadata_batch_reject_bad_direct_files_pre_job(self):
        with patch.object(self.runtime.job_store, "create_job", wraps=self.runtime.job_store.create_job) as create_job:
            single = self.client.post(
                "/process-image",
                data={
                    "payload": json.dumps({"latitude": "1", "longitude": "2"}),
                    "image": (io.BytesIO(b"not an image"), "bad.png"),
                },
                content_type="multipart/form-data",
            )
            batch = self.client.post(
                "/process-images",
                data={
                    "payload": json.dumps({
                        "images": [{"latitude": "1", "longitude": "2", "fileIndex": 0}]
                    }),
                    "images": [(io.BytesIO(b"not an image"), "bad.png")],
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(single.status_code, 400)
        self.assertEqual(batch.status_code, 400)
        create_job.assert_not_called()

    def test_routes_reject_unconsumed_file_parts(self):
        single = self.client.post(
            "/process-image",
            data={
                "payload": json.dumps({"latitude": "1", "longitude": "2"}),
                "image": [
                    (io.BytesIO(image_bytes()), "one.png"),
                    (io.BytesIO(image_bytes()), "unused.png"),
                ],
            },
            content_type="multipart/form-data",
        )
        qr = self.client.post(
            "/api/qr-code",
            data={
                "url": "https://example.com",
                "reference_image": (io.BytesIO(image_bytes()), "reference.png"),
                "unused": (io.BytesIO(image_bytes()), "unused.png"),
            },
            content_type="multipart/form-data",
        )
        palette = self.client.post(
            "/api/palette",
            data={
                "num_colors": "3",
                "image": (io.BytesIO(image_bytes()), "palette.png"),
                "unused": (io.BytesIO(image_bytes()), "unused.png"),
            },
            content_type="multipart/form-data",
        )
        preview = self.client.post(
            "/api/preview-sources",
            data={
                "image": (io.BytesIO(image_bytes()), "source.png"),
                "unused": (io.BytesIO(image_bytes()), "unused.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(single.status_code, 400)
        self.assertEqual(qr.status_code, 400)
        self.assertEqual(palette.status_code, 400)
        self.assertEqual(preview.status_code, 400)

    def test_staged_and_direct_border_parts_are_ordered_and_all_admitted_together(self):
        staged = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(image_bytes()), "same name.png")},
            content_type="multipart/form-data",
        )
        source_id = staged.get_json()["source_id"]
        valid_payload = {
            "borderSize": 0,
            "aspectRatio": "Default",
            "sourceIds": [source_id, None],
            "clientImageIds": ["staged-first", "direct-second"],
        }
        data = {
            "images": (io.BytesIO(image_bytes("JPEG")), "same name.jpg"),
            "payload": json.dumps(valid_payload),
        }
        response = self.client.post("/white-border", data=data, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 202, response.get_data(as_text=True))
        job = self.wait_for_job(response.get_json()["id"])
        self.assertEqual(job["status"], "succeeded", job.get("error"))
        self.assertEqual(
            [item["client_image_id"] for item in job["outputs"]],
            ["staged-first", "direct-second"],
        )

        invalid_data = {
            "images": (io.BytesIO(b"unreadable image"), "unused-invalid.png"),
            "payload": json.dumps(valid_payload),
        }
        with patch.object(self.runtime.job_store, "create_job", wraps=self.runtime.job_store.create_job) as create_job:
            rejected = self.client.post("/white-border", data=invalid_data, content_type="multipart/form-data")
        self.assertEqual(rejected.status_code, 400)
        create_job.assert_not_called()

    def test_unicode_duplicate_names_get_distinct_safe_inputs(self):
        payload = {
            "borderSize": 0,
            "aspectRatio": "Default",
            "clientImageIds": ["first", "second"],
        }
        data = {
            "images": [
                (io.BytesIO(image_bytes("PNG", (24, 16))), "naïve family.png"),
                (io.BytesIO(image_bytes("PNG", (16, 24))), "naïve family.png"),
            ],
            "payload": json.dumps(payload),
        }
        response = self.client.post("/white-border", data=data, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 202, response.get_data(as_text=True))
        job = self.wait_for_job(response.get_json()["id"])
        self.assertEqual(job["status"], "succeeded", job.get("error"))
        self.assertEqual(len({item["output_filename"] for item in job["outputs"]}), 2)
        self.assertEqual([item["client_image_id"] for item in job["outputs"]], ["first", "second"])

    def test_injected_file_pixel_and_body_limits_return_safe_413(self):
        app, runtime, client = self.new_client(
            "small-file-limits",
            MAX_CONTENT_LENGTH=256,
            TOOLKIT_PREVIEW_MAX_SOURCE_BYTES=64,
            TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS=100,
        )
        self.assertEqual(runtime.preview_source_store.max_source_bytes, 64)
        self.assertEqual(runtime.preview_source_store.max_source_pixels, 100)
        response = client.post(
            "/white-border",
            data={"images": (io.BytesIO(image_bytes()), "large.png"), "payload": "{}"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(set(response.get_json()), {"error"})

        app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
        response = client.post(
            "/white-border",
            data={"images": (io.BytesIO(image_bytes()), "large.png"), "payload": "{}"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(set(response.get_json()), {"error"})

        pixel_app, pixel_runtime, pixel_client = self.new_client(
            "small-pixel-limit",
            MAX_CONTENT_LENGTH=1024 * 1024,
            TOOLKIT_PREVIEW_MAX_SOURCE_BYTES=1024 * 1024,
            TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS=100,
        )
        self.assertEqual(pixel_runtime.preview_source_store.max_source_pixels, 100)
        response = pixel_client.post(
            "/white-border",
            data={"images": (io.BytesIO(image_bytes(size=(24, 16))), "many.png"), "payload": "{}"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 413)

        _pillow_app, _pillow_runtime, pillow_client = self.new_client(
            "pillow-warning-limit",
            MAX_CONTENT_LENGTH=1024 * 1024,
            TOOLKIT_PREVIEW_MAX_SOURCE_BYTES=1024 * 1024,
            TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS=1000,
        )
        with patch("services.image_intake.Image.MAX_IMAGE_PIXELS", 100):
            pillow_response = pillow_client.post(
                "/api/preview-sources",
                data={"image": (io.BytesIO(image_bytes(size=(24, 16))), "many.png")},
                content_type="multipart/form-data",
            )
        self.assertEqual(pillow_response.status_code, 413)
        self.assertIn("100 pixels", pillow_response.get_json()["error"])

        _global_app, _global_runtime, global_client = self.new_client(
            "small-body-limit",
            MAX_CONTENT_LENGTH=64,
        )
        registration = global_client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(image_bytes()), "large.png")},
            content_type="multipart/form-data",
        )
        qr = global_client.post(
            "/api/qr-code",
            data={"url": "https://example.com/" + "x" * 100},
            content_type="multipart/form-data",
        )
        metadata_preview = global_client.post(
            "/api/previews/metadata",
            data=json.dumps({"source_id": "a" * 32, "settings": {"title": "x" * 128}}),
            content_type="application/json",
        )
        self.assertEqual(registration.status_code, 413)
        self.assertEqual(
            registration.get_json()["error"],
            "The uploaded request is too large. Reduce its size and try again.",
        )
        self.assertEqual(qr.status_code, 413)
        self.assertEqual(
            qr.get_json()["error"],
            "The uploaded request is too large. Reduce its size and try again.",
        )
        self.assertEqual(metadata_preview.status_code, 413)

    def test_palette_direct_limits_keep_html_and_json_errors(self):
        _app, runtime, client = self.new_client(
            "palette-file-limit",
            TOOLKIT_PREVIEW_MAX_SOURCE_BYTES=64,
        )
        upload = image_bytes()
        with patch.object(runtime.job_store, "create_job", wraps=runtime.job_store.create_job) as create_job:
            legacy = client.post(
                "/palette",
                data={"num_colors": "3", "image": (io.BytesIO(upload), "large.png")},
                content_type="multipart/form-data",
            )
            api = client.post(
                "/api/palette",
                data={"num_colors": "3", "image": (io.BytesIO(upload), "large.png")},
                content_type="multipart/form-data",
            )
        self.assertEqual(legacy.status_code, 413)
        self.assertIn("text/html", legacy.content_type)
        self.assertEqual(api.status_code, 413)
        self.assertEqual(set(api.get_json()), {"error"})
        create_job.assert_not_called()


if __name__ == "__main__":
    unittest.main()
