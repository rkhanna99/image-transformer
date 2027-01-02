"""Privacy regressions for diagnostics, stored failures, and public job DTOs."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from concurrent.futures import Future
import io
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, UnidentifiedImageError

from application import create_app
from processing_scripts.helpers import generate_metadata_image, get_coordinates_from_address
from services.job_uploads import clear_job_uploads


PRIVATE_VALUE = "LUNA07_PRIVATE_SENTINEL_4c10f7"
PRIVATE_ADDRESS = "LUNA07_ADDRESS_SENTINEL_4c10f7"
PRIVATE_TITLE = "LUNA07_TITLE_SENTINEL_4c10f7"
PRIVATE_DATE = "LUNA07_DATE_SENTINEL_4c10f7"
PRIVATE_PATH = "/private/LUNA07_PATH_SENTINEL_4c10f7/output.jpg"
SAFE_JOB_ERROR = "Unable to process this job. Check the image and settings, then try again."
SAFE_IMAGE_ERROR = "Unable to read this image. Please upload a valid, supported image file."


@contextmanager
def capture_diagnostics():
    stdout = io.StringIO()
    stderr = io.StringIO()
    log_output = io.StringIO()
    handler = logging.StreamHandler(log_output)
    root_logger = logging.getLogger()
    previous_level = root_logger.level
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(handler)
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            yield stdout, stderr, log_output
    finally:
        root_logger.removeHandler(handler)
        root_logger.setLevel(previous_level)
        handler.close()


class PublicJobDataTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory(prefix="luna07-public-data-")
        root = Path(self.storage.name)
        self.app = create_app({
            "TESTING": True,
            "TOOLKIT_JOB_STORE": str(root / "jobs"),
            "TOOLKIT_UPLOAD_ROOT": str(root / "uploads" / "jobs"),
            "TOOLKIT_PREVIEW_ROOT": str(root / "preview-sources"),
        }, serves_requests=False)
        self.runtime = self.app.extensions["image_transformer"]
        self.client = self.app.test_client()

    def tearDown(self):
        self.runtime.close()
        self.storage.cleanup()

    @staticmethod
    def _diagnostic_text(captured) -> str:
        return "\n".join(stream.getvalue() for stream in captured)

    @staticmethod
    def _png_bytes() -> bytes:
        image = Image.new("RGB", (48, 32), (120, 90, 60))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_metadata_render_and_upload_diagnostics_omit_user_values(self):
        from services.image_upload_service import process_metadata_overlay_path

        image_path = Path(self.storage.name) / "input.png"
        output_root = Path(self.storage.name) / "outputs"
        output_root.mkdir()
        image_path.write_bytes(self._png_bytes())
        metadata = {
            "Make": "Camera Sentinel",
            "Model": "Model Sentinel",
            "DateTimeOriginal": PRIVATE_DATE,
            "FNumber": 2.8,
            "ShutterSpeedValue": "1/60",
            "ISOSpeedRatings": 100,
        }
        form = {
            "address": PRIVATE_ADDRESS,
            "latitude": "12.345678",
            "longitude": "-98.765432",
            "photoName": PRIVATE_TITLE,
            "aspectRatio": "Default",
            "showColorStrip": False,
        }

        with capture_diagnostics() as captured:
            process_metadata_overlay_path(
                str(image_path),
                "input.png",
                form,
                str(output_root),
                prepared_metadata=metadata,
                prepared_palette=[],
            )
            generate_metadata_image(metadata, 96, 64, img_name=PRIVATE_TITLE)
            with patch(
                "services.image_upload_service.process_prepared_image",
                side_effect=RuntimeError(PRIVATE_VALUE),
            ):
                with self.assertRaises(RuntimeError):
                    process_metadata_overlay_path(
                        str(image_path),
                        "input.png",
                        form,
                        str(output_root),
                        prepared_metadata=metadata,
                        prepared_palette=[],
                    )

        diagnostic_text = self._diagnostic_text(captured)
        for private_value in (PRIVATE_ADDRESS, PRIVATE_TITLE, PRIVATE_DATE, "12.345678", "-98.765432"):
            with self.subTest(private_value=private_value):
                self.assertNotIn(private_value, diagnostic_text)

    def test_geocoder_failures_are_mapped_without_tracebacks_or_provider_text(self):
        with patch("processing_scripts.helpers.Nominatim") as provider:
            provider.return_value.geocode.side_effect = OSError(PRIVATE_VALUE)
            with capture_diagnostics() as captured:
                with self.assertRaisesRegex(ValueError, "Could not look up this address"):
                    get_coordinates_from_address(PRIVATE_ADDRESS)

        diagnostic_text = self._diagnostic_text(captured)
        self.assertNotIn(PRIVATE_VALUE, diagnostic_text)
        self.assertNotIn(PRIVATE_ADDRESS, diagnostic_text)
        self.assertNotIn("Traceback", diagnostic_text)

    def test_location_provider_errors_keep_status_and_safe_messages(self):
        with patch.object(self.runtime.location_service, "geocoder", side_effect=ValueError(PRIVATE_VALUE)):
            with capture_diagnostics() as captured:
                reflected = self.client.post(
                    "/api/location/resolve",
                    json={"address": PRIVATE_ADDRESS},
                )
        self.assertEqual(reflected.status_code, 400)
        self.assertNotIn(PRIVATE_VALUE, reflected.get_data(as_text=True))

        with patch.object(self.runtime.location_service, "geocoder", side_effect=RuntimeError(PRIVATE_VALUE)):
            with capture_diagnostics() as provider_captured:
                failed = self.client.post(
                    "/api/location/resolve",
                    json={"address": PRIVATE_ADDRESS},
                )
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn(PRIVATE_VALUE, failed.get_data(as_text=True))
        diagnostic_text = self._diagnostic_text(captured) + self._diagnostic_text(provider_captured)
        self.assertNotIn(PRIVATE_VALUE, diagnostic_text)
        self.assertNotIn(PRIVATE_ADDRESS, diagnostic_text)
        self.assertNotIn("Traceback", diagnostic_text)

        with patch.object(self.runtime.location_service, "geocoder", side_effect=ValueError("Place was not found.")):
            known = self.client.post("/api/location/resolve", json={"address": "Somewhere"})
        self.assertEqual(known.status_code, 400)
        self.assertEqual(known.get_json()["error"], "Place was not found.")

    def test_preview_render_failures_do_not_log_raw_details(self):
        registered = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(self._png_bytes()), "preview.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(registered.status_code, 201, registered.get_json())
        source_id = registered.get_json()["source_id"]

        with patch.object(self.runtime.preview_service, "display_path", side_effect=OSError(PRIVATE_PATH)):
            with capture_diagnostics() as display_captured:
                display = self.client.get(f"/api/preview-sources/{source_id}/display")
        self.assertEqual(display.status_code, 400)
        self.assertEqual(display.get_json()["error"], "Unable to decode this image for preview.")

        settings = {
            "photoName": "Preview title",
            "address": "",
            "latitude": "0",
            "longitude": "0",
            "showColorStrip": False,
        }
        with patch.object(self.runtime.preview_service, "metadata_preview", side_effect=OSError(PRIVATE_PATH)):
            with capture_diagnostics() as metadata_captured:
                preview = self.client.post("/api/previews/metadata", json={
                    "source_id": source_id,
                    "revision": 7,
                    "settings": settings,
                })
        self.assertEqual(preview.status_code, 400)
        self.assertEqual(preview.get_json()["error"], "Unable to render this metadata preview.")

        diagnostic_text = self._diagnostic_text(display_captured) + self._diagnostic_text(metadata_captured)
        self.assertNotIn(PRIVATE_PATH, diagnostic_text)
        self.assertNotIn("Traceback", diagnostic_text)

    def test_cleanup_logs_only_safe_counts_and_event_codes(self):
        upload_root = Path(self.storage.name) / "cleanup-root"
        successful_job = upload_root / ("a" * 32)
        failed_job = upload_root / ("b" * 32)
        successful_job.mkdir(parents=True)
        failed_job.mkdir()

        with patch("services.job_uploads.shutil.rmtree", side_effect=[None, OSError(PRIVATE_VALUE)]):
            with capture_diagnostics() as captured:
                clear_job_uploads(upload_root)

        diagnostic_text = self._diagnostic_text(captured)
        self.assertNotIn(str(upload_root), diagnostic_text)
        self.assertNotIn(PRIVATE_VALUE, diagnostic_text)
        self.assertNotIn("Traceback", diagnostic_text)

    def test_public_job_projection_omits_private_fields_preserves_contract_and_history(self):
        job = self.runtime.job_store.create_job("metadata", "metadata", 1)
        job_folder = self.runtime.upload_root / job["id"]
        job_folder.mkdir(parents=True)
        (job_folder / "processed.png").write_bytes(self._png_bytes())
        record = self.runtime.job_store.load_job(job["id"])
        record.update({
            "status": "succeeded",
            "outputs": [{
                "input_filename": "/private/LUNA07_PATH_SENTINEL_4c10f7/original.png",
                "output_filename": "processed.png",
                "output_path": PRIVATE_PATH,
                "preview_filename": "/private/LUNA07_PATH_SENTINEL_4c10f7/preview.png",
                "preview_path": PRIVATE_PATH,
                "client_image_id": "client-item-42",
                "metadata_options": {
                    "overlayStyle": "card",
                    "themeTone": "slate-dark",
                    "showGpsCoordinates": False,
                    "showColorStrip": True,
                    "private_path": PRIVATE_PATH,
                },
                "photo_title": "Published title",
                "internal_diagnostic": PRIVATE_VALUE,
            }],
            "error": PRIVATE_VALUE,
            "internal_path": PRIVATE_PATH,
            "palette": [{"hex": "#123456", "frequency": 1.0, "private_path": PRIVATE_PATH}],
        })
        self.runtime.job_store.save_job(record)
        stored_record = self.runtime.job_store.load_job(job["id"])
        stored_bytes = self.runtime.job_store.job_path(job["id"]).read_bytes()

        response = self.client.get(f"/api/jobs/{job['id']}")
        self.assertEqual(response.status_code, 200, response.get_json())
        public = response.get_json()
        self.assertEqual(public["id"], stored_record["id"])
        self.assertEqual(public["type"], stored_record["type"])
        self.assertEqual(public["source"], stored_record["source"])
        self.assertEqual(public["status"], "succeeded")
        self.assertEqual(public["total_items"], 1)
        self.assertEqual(public["created_at"], stored_record["created_at"])
        self.assertEqual(public["updated_at"], stored_record["updated_at"])
        self.assertEqual(public["error"], SAFE_JOB_ERROR)
        self.assertEqual(public["outputs"], [{
            "input_filename": "original.png",
            "output_filename": "processed.png",
            "preview_filename": "preview.png",
            "client_image_id": "client-item-42",
            "metadata_options": {
                "overlayStyle": "card",
                "themeTone": "slate-dark",
                "showGpsCoordinates": False,
                "showColorStrip": True,
            },
            "photo_title": "Published title",
        }])
        self.assertEqual(public["preview_urls"], public["image_urls"])
        self.assertEqual(public["outputs"][0]["preview_filename"], "preview.png")
        self.assertEqual(public["palette"], [{"hex": "#123456", "frequency": 1.0}])
        public_json = json.dumps(public)
        self.assertNotIn(PRIVATE_VALUE, public_json)
        self.assertNotIn(PRIVATE_PATH, public_json)
        self.assertEqual(self.runtime.job_store.job_path(job["id"]).read_bytes(), stored_bytes)

        historical = self.runtime.job_store.create_job("metadata", "metadata", 1)
        (self.runtime.upload_root / historical["id"]).mkdir()
        old_record = self.runtime.job_store.load_job(historical["id"])
        old_record.update({
            "status": "failed",
            "error": "Job interrupted by application restart",
            "outputs": [{
                "output_filename": "historical.png",
                "output_path": PRIVATE_PATH,
                "metadata_options": {
                    "overlayStyle": ["card"],
                    "themeTone": {"private": PRIVATE_PATH},
                },
            }],
        })
        self.runtime.job_store.save_job(old_record)
        old_record = self.runtime.job_store.load_job(historical["id"])
        old_bytes = self.runtime.job_store.job_path(historical["id"]).read_bytes()
        old_public = self.client.get(f"/api/jobs/{historical['id']}")
        self.assertEqual(old_public.status_code, 200)
        old_payload = old_public.get_json()
        self.assertEqual(old_payload["error"], "Job interrupted by application restart")
        self.assertEqual(old_payload["updated_at"], old_record["updated_at"])
        self.assertNotIn("metadata_options", old_payload["outputs"][0])
        self.assertNotIn(PRIVATE_PATH, json.dumps(old_payload))
        self.assertEqual(self.runtime.job_store.job_path(historical["id"]).read_bytes(), old_bytes)

    def test_failed_queue_and_both_palette_entrypoints_store_safe_errors(self):
        failed_job = self.runtime.job_store.create_job("metadata", "metadata", 1)
        future = Future()
        future.set_exception(RuntimeError(PRIVATE_VALUE))
        with capture_diagnostics() as captured:
            self.runtime.job_queue._finalize_job(failed_job["id"], future)
        stored_failure = self.runtime.job_store.load_job(failed_job["id"])
        self.assertEqual(stored_failure["status"], "failed")
        self.assertEqual(stored_failure["error"], SAFE_JOB_ERROR)
        self.assertNotIn(PRIVATE_VALUE, self._diagnostic_text(captured))
        self.assertNotIn("Traceback", self._diagnostic_text(captured))

        class ImageStub:
            filename = "palette.png"

        with patch("services.palette_exports.process_color_palette", side_effect=ValueError(PRIVATE_VALUE)):
            with self.assertRaises(ValueError):
                self.runtime.palette_exports.legacy_upload(ImageStub(), 3)
        with patch("services.palette_exports.process_color_palette_result", side_effect=ValueError(PRIVATE_VALUE)):
            with self.assertRaises(ValueError):
                self.runtime.palette_exports.api_export(
                    image=ImageStub(),
                    source_id=None,
                    workspace_id="synthetic-workspace",
                    count=3,
                    client_id="client-palette-42",
                )

        stored_palette_failures = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in self.runtime.job_store.root.glob("*.json")
            if json.loads(path.read_text(encoding="utf-8")).get("type") == "palette"
        ]
        self.assertEqual(len(stored_palette_failures), 2)
        self.assertTrue(all(job["status"] == "failed" for job in stored_palette_failures))
        self.assertTrue(all(job["error"] == SAFE_JOB_ERROR for job in stored_palette_failures))

        unreadable_job = self.runtime.job_store.create_job("metadata", "metadata", 1)
        unreadable_future = Future()
        unreadable_future.set_exception(UnidentifiedImageError(PRIVATE_PATH))
        self.runtime.job_queue._finalize_job(unreadable_job["id"], unreadable_future)
        public_unreadable = self.client.get(f"/api/jobs/{unreadable_job['id']}")
        self.assertEqual(public_unreadable.status_code, 200)
        self.assertEqual(public_unreadable.get_json()["error"], SAFE_IMAGE_ERROR)

    def test_palette_routes_keep_safe_400_and_404_contracts_and_redact_unknown_failures(self):
        self.app.config["PROPAGATE_EXCEPTIONS"] = False
        upload = (io.BytesIO(self._png_bytes()), "palette.png")
        with patch("services.palette_exports.process_color_palette", side_effect=RuntimeError(PRIVATE_VALUE)):
            with capture_diagnostics() as legacy_captured:
                legacy = self.client.post(
                    "/palette",
                    data={"num_colors": "3", "image": upload},
                    content_type="multipart/form-data",
                )
        self.assertEqual(legacy.status_code, 500)
        self.assertNotIn(PRIVATE_VALUE, legacy.get_data(as_text=True))

        api_upload = (io.BytesIO(self._png_bytes()), "palette.png")
        with patch("services.palette_exports.process_color_palette_result", side_effect=RuntimeError(PRIVATE_VALUE)):
            with capture_diagnostics() as api_captured:
                api = self.client.post(
                    "/api/palette",
                    data={"num_colors": "3", "image": api_upload},
                    content_type="multipart/form-data",
                )
        self.assertEqual(api.status_code, 500)
        self.assertEqual(api.get_json()["error"], SAFE_JOB_ERROR)

        diagnostic_text = self._diagnostic_text(legacy_captured) + self._diagnostic_text(api_captured)
        self.assertNotIn(PRIVATE_VALUE, diagnostic_text)
        self.assertNotIn("Traceback", diagnostic_text)
        palette_records = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in self.runtime.job_store.root.glob("*.json")
        ]
        failed_palette_records = [job for job in palette_records if job.get("type") == "palette"]
        self.assertEqual(len(failed_palette_records), 2)
        self.assertTrue(all(job["status"] == "failed" for job in failed_palette_records))
        self.assertTrue(all(job["error"] == SAFE_JOB_ERROR for job in failed_palette_records))

        invalid_count = self.client.post(
            "/api/palette",
            data={"num_colors": PRIVATE_VALUE, "image": (io.BytesIO(self._png_bytes()), "palette.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(invalid_count.status_code, 400)
        self.assertEqual(invalid_count.get_json()["error"], "Choose a whole number of colors between 1 and 32.")
        self.assertNotIn(PRIVATE_VALUE, invalid_count.get_data(as_text=True))

        invalid_client_id = self.client.post(
            "/api/palette",
            data={
                "num_colors": "3",
                "clientImageId": "x" * 129,
                "image": (io.BytesIO(self._png_bytes()), "palette.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(invalid_client_id.status_code, 400)
        self.assertEqual(invalid_client_id.get_json()["error"], "clientImageId must be 128 characters or fewer")

        missing_source = self.client.post(
            "/api/palette",
            data={"source_id": "missing-source", "num_colors": "3"},
            content_type="multipart/form-data",
        )
        self.assertEqual(missing_source.status_code, 404)


if __name__ == "__main__":
    unittest.main()
