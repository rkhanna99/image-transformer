import io
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import random
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

_test_storage = tempfile.TemporaryDirectory(prefix="image-toolkit-preview-source-tests-")
from application import create_app
from services import job_artifacts
from services.preview_source_store import (
    PreviewSourceCapacity,
    PreviewSourceInvalid,
    PreviewSourceNotFound,
    PreviewSourceTooLarge,
    PreviewSourceStore,
)
from processing_scripts.color_palette import extract_dominant_palette
from processing_scripts.image_transformer import process_prepared_image
from processing_scripts.metadata_renderers import MetadataRenderOptions
from services import preview_analysis as preview_analysis_module
from services.preview_analysis import PreviewAnalysisCache

app = create_app({
    "TESTING": True,
    "PROPAGATE_EXCEPTIONS": False,
    "TOOLKIT_JOB_STORE": str(Path(_test_storage.name) / "jobs"),
    "TOOLKIT_UPLOAD_ROOT": str(Path(_test_storage.name) / "uploads" / "jobs"),
    "TOOLKIT_PREVIEW_ROOT": str(Path(_test_storage.name) / "preview-sources"),
}, serves_requests=False)
app_module = app.extensions["image_transformer"]
STATIC_UPLOAD_ROOT = app_module.upload_root
job_store = app_module.job_store
preview_analysis_cache = app_module.preview_analysis_cache
preview_compute_slot = app_module.preview_compute_slot
preview_source_store = app_module.preview_source_store
save_staged_source = job_artifacts.save_staged_source


def tearDownModule():
    app_module.close()
    _test_storage.cleanup()


def oriented_jpeg_bytes():
    image = Image.new("RGB", (32, 20), (20, 90, 170))
    exif = Image.Exif()
    exif[274] = 6
    output = io.BytesIO()
    image.save(output, format="JPEG", exif=exif)
    return output.getvalue()


def colorful_png_bytes():
    colors = (
        (20, 40, 180), (210, 30, 45), (35, 170, 70), (235, 190, 30),
        (120, 50, 170), (20, 160, 180), (230, 110, 35), (80, 80, 90),
    )
    image = Image.new("RGBA", (40, 32))
    pixels = image.load()
    for y in range(image.height):
        for x in range(image.width):
            red, green, blue = colors[(x // 5 + (y // 8) * 3) % len(colors)]
            pixels[x, y] = (red, green, blue, 0 if (x + y) % 11 == 0 else 255)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def high_entropy_png_bytes():
    image = Image.frombytes("RGB", (256, 256), random.Random(9001).randbytes(256 * 256 * 3))
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=False)
    return output.getvalue()


def png_bytes(color):
    image = Image.new("RGB", (96, 64), color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class PreviewSourceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary_root = tempfile.TemporaryDirectory(prefix="image-toolkit-preview-store-")
        self.now = [1000.0]
        self.store = PreviewSourceStore(
            self.temporary_root.name,
            idle_ttl_seconds=60,
            max_source_bytes=1024 * 1024,
            max_source_pixels=10_000,
            max_total_bytes=1024 * 1024,
            max_sources=2,
            display_max_edge=16,
            clock=lambda: self.now[0],
        )

    def tearDown(self):
        self.temporary_root.cleanup()

    def register(self, workspace="workspace-a", payload=None):
        return self.store.register(
            io.BytesIO(payload if payload is not None else oriented_jpeg_bytes()),
            "landscape photo.jpg",
            workspace,
        )

    def test_inspects_exif_orientation_and_caches_bounded_display(self):
        source = self.register()
        self.assertEqual((source.width, source.height), (20, 32))
        display = self.store.create_display_image(source)
        with Image.open(display) as image:
            self.assertEqual(image.size, (10, 16))
            self.assertEqual(image.format, "PNG")

    def test_idle_sweep_reclaims_sources_without_new_requests(self):
        source = self.register()
        self.now[0] += 61

        self.assertEqual(self.store.sweep_expired(), 1)
        self.assertFalse(source.directory.exists())
        self.assertEqual(self.store.sweep_expired(), 0)

    def test_background_sweeper_reclaims_idle_sources_without_traffic(self):
        source = self.register()
        self.store.start_expiry_sweeper(interval_seconds=0.01)
        self.addCleanup(self.store._sweeper_stop.set)
        self.addCleanup(lambda: self.store._sweeper_thread.join(timeout=1))
        self.now[0] += 61

        deadline = time.monotonic() + 1
        while source.directory.exists() and time.monotonic() < deadline:
            time.sleep(0.01)

        self.assertFalse(source.directory.exists(), "The background sweeper must expire abandoned uploads while idle.")

    def test_display_derivative_counts_against_storage_budget(self):
        source = self.register()
        self.store.max_total_bytes = source.byte_size + 1

        with self.assertRaises(PreviewSourceCapacity):
            self.store.create_display_image(source)

        self.assertTrue(source.original_path.is_file())
        self.assertFalse((source.directory / "display.png").exists())
        first_metrics = self.store.metrics
        self.store.max_total_bytes = source.byte_size + 10_000
        self.store.create_display_image(source)
        self.assertEqual(self.store.metrics["display_derivatives"], 1)
        self.assertEqual(first_metrics["uploads"], 1)
        self.assertEqual(first_metrics["uploaded_bytes"], source.byte_size)
        self.assertEqual(
            self.store._source_disk_bytes(source),
            source.byte_size + source.display_path.stat().st_size,
            "The display derivative is part of the source's committed storage cost.",
        )

    def test_display_derivative_does_not_consume_a_source_slot(self):
        self.store.max_sources = 1
        source = self.register()

        display = self.store.create_display_image(source)

        self.assertTrue(display.is_file())
        self.assertEqual(len(self.store._sources), 1)

    def test_source_is_scoped_to_its_workspace(self):
        source = self.register()
        with self.assertRaises(PreviewSourceNotFound):
            with self.store.lease(source.source_id, "workspace-b"):
                pass
        self.assertTrue(source.original_path.is_file())
        self.assertFalse(self.store.release(source.source_id, "workspace-b"))

    def test_release_waits_for_an_active_reader(self):
        source = self.register()
        with self.store.lease(source.source_id, "workspace-a"):
            self.assertTrue(self.store.release(source.source_id, "workspace-a"))
            self.assertTrue(source.original_path.is_file())
            with self.assertRaises(PreviewSourceNotFound):
                with self.store.lease(source.source_id, "workspace-a"):
                    pass
        self.assertFalse(source.directory.exists())

    def test_expired_sources_are_deleted_and_not_recoverable(self):
        source = self.register()
        self.now[0] += 61
        with self.assertRaises(PreviewSourceNotFound):
            with self.store.lease(source.source_id, "workspace-a"):
                pass
        self.assertFalse(source.directory.exists())

    def test_unexpired_source_recovers_after_store_restart(self):
        source = self.register()
        restarted_store = PreviewSourceStore(
            self.temporary_root.name,
            idle_ttl_seconds=60,
            max_source_bytes=1024 * 1024,
            max_source_pixels=10_000,
            max_total_bytes=1024 * 1024,
            max_sources=2,
            display_max_edge=16,
            clock=lambda: self.now[0],
        )
        with restarted_store.lease(source.source_id, "workspace-a") as recovered:
            self.assertEqual(recovered.original_path.read_bytes(), source.original_path.read_bytes())

    def test_expired_and_interrupted_upload_directories_are_cleaned_after_restart(self):
        source = self.register()
        self.now[0] += 61
        interrupted_upload = Path(self.temporary_root.name) / "interrupted"
        interrupted_upload.mkdir()
        (interrupted_upload / "original").write_bytes(b"partial")
        restarted_store = PreviewSourceStore(
            self.temporary_root.name,
            idle_ttl_seconds=60,
            max_source_bytes=1024 * 1024,
            max_source_pixels=10_000,
            max_total_bytes=1024 * 1024,
            max_sources=2,
            display_max_edge=16,
            clock=lambda: self.now[0],
        )
        self.assertFalse(source.directory.exists())
        self.assertFalse(interrupted_upload.exists())
        self.assertEqual(restarted_store.metrics["uploads"], 0)

    def test_capacity_preserves_active_source_leases(self):
        first = self.register()
        second = self.register()
        with self.store.lease(first.source_id, "workspace-a"), self.store.lease(second.source_id, "workspace-a"):
            with self.assertRaises(PreviewSourceCapacity):
                self.register()
            self.assertTrue(first.original_path.is_file())
            self.assertTrue(second.original_path.is_file())

    def test_invalid_and_oversized_inputs_leave_no_source_directory(self):
        with self.assertRaises(PreviewSourceInvalid):
            self.register(payload=b"not an image")
        with self.assertRaises(PreviewSourceTooLarge):
            self.store.register(io.BytesIO(b"x" * (1024 * 1024 + 1)), "large.bin", "workspace-a")
        self.assertEqual(list(Path(self.temporary_root.name).iterdir()), [])

    def test_metadata_and_palette_analysis_are_reused_until_source_release(self):
        source = self.register(payload=colorful_png_bytes())
        analysis = PreviewAnalysisCache(self.store)
        with patch(
            "services.preview_analysis.get_raw_image_metadata",
            wraps=preview_analysis_module.get_raw_image_metadata,
        ) as metadata_reader:
            self.assertEqual(analysis.metadata(source, 0, 0)["GPSLatitudeRef"], "N")
            self.assertEqual(analysis.metadata(source, -1, -2)["GPSLatitudeRef"], "S")
            self.assertEqual(metadata_reader.call_count, 1)

        first_palette = analysis.palette(source, original_style=False, count=6)
        repeated_palette = analysis.palette(source, original_style=False, count=6)
        second_count = analysis.palette(source, original_style=False, count=3)
        with Image.open(source.original_path) as original:
            expected = extract_dominant_palette(original, 6)
        self.assertIs(first_palette, repeated_palette)
        self.assertEqual(
            [tuple(color.rgb) for color in first_palette.colors],
            [tuple(color.rgb) for color in expected.colors],
        )
        self.assertEqual(analysis.metrics["analysis_samples"], 1)
        self.assertEqual(analysis.metrics["palette_fits"], 2)
        self.assertNotEqual(first_palette.number_of_colors, second_count.number_of_colors)

        analysis.release_source(source.source_id)
        self.assertNotIn(source.source_id, analysis._sources)

    def test_original_palette_cache_matches_frozen_preupgrade_results(self):
        source = self.register(payload=colorful_png_bytes())
        analysis = PreviewAnalysisCache(self.store)
        first = analysis.palette(source, original_style=True, count=7)
        second = analysis.palette(source, original_style=True, count=7)
        expected = [
            ((20, 100, 179), 0.23712158203125),
            ((89, 84, 91), 0.1506500244140625),
            ((225, 110, 37), 0.12750244140625),
            ((117, 50, 167), 0.1262969970703125),
            ((37, 169, 71), 0.1224365234375),
            ((233, 189, 30), 0.118011474609375),
            ((209, 30, 45), 0.11798095703125),
        ]
        self.assertIs(first, second)
        self.assertEqual(
            [(tuple(int(channel) for channel in color.rgb), color.freq) for color in first.colors],
            expected,
        )

    def test_concurrent_requests_share_one_palette_fit(self):
        source = self.register(payload=colorful_png_bytes())
        analysis = PreviewAnalysisCache(self.store)
        barrier = threading.Barrier(4)
        extractor = preview_analysis_module.extract_dominant_palette

        def delayed_extraction(image, count):
            time.sleep(0.03)
            return extractor(image, count)

        def request_palette(_):
            barrier.wait(timeout=2)
            return analysis.palette(source, original_style=False, count=6)

        with patch("services.preview_analysis.extract_dominant_palette", side_effect=delayed_extraction) as fit:
            with ThreadPoolExecutor(max_workers=4) as workers:
                palettes = list(workers.map(request_palette, range(4)))
        self.assertEqual(fit.call_count, 1)
        self.assertTrue(all(palette is palettes[0] for palette in palettes))
        self.assertEqual(analysis.metrics["palette_fits"], 1)


class PreviewSourceApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        app_module.location_service.lookup.cache_clear()

    def tearDown(self):
        app_module.location_service.lookup.cache_clear()

    def test_committed_address_lookup_normalizes_and_caches_success(self):
        with patch.object(app_module.location_service, "geocoder", return_value=(46.5, 7.7)) as geocode:
            first = self.client.post("/api/location/resolve", json={"address": "  Oeschinensee   Switzerland "})
            second = self.client.post("/api/location/resolve", json={"address": "oeschinensee switzerland"})
        self.assertEqual(first.status_code, 200, first.get_json())
        self.assertEqual(second.status_code, 200, second.get_json())
        self.assertEqual(first.get_json(), {"latitude": 46.5, "longitude": 7.7})
        self.assertEqual(geocode.call_count, 1)
        geocode.assert_called_once_with("oeschinensee switzerland")

    def test_failed_address_lookup_is_reported_and_not_cached(self):
        with patch.object(app_module.location_service, "geocoder", side_effect=[ValueError("Place was not found."), (0.0, -0.0)]) as geocode:
            failed = self.client.post("/api/location/resolve", json={"address": "Somewhere"})
            succeeded = self.client.post("/api/location/resolve", json={"address": "Somewhere"})
        self.assertEqual(failed.status_code, 400)
        self.assertEqual(failed.get_json()["error"], "Place was not found.")
        self.assertEqual(succeeded.status_code, 200, succeeded.get_json())
        self.assertEqual(succeeded.get_json(), {"latitude": 0.0, "longitude": 0.0})
        self.assertEqual(geocode.call_count, 2)

    def test_address_lookup_validates_json_and_address(self):
        self.assertEqual(self.client.post("/api/location/resolve", data="null", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post("/api/location/resolve", json={"address": "  "}).status_code, 400)
        self.assertEqual(self.client.post("/api/location/resolve", json={"address": "x" * 1001}).status_code, 400)

    def await_job(self, job_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            response = self.client.get(f"/api/jobs/{job_id}")
            self.assertEqual(response.status_code, 200)
            job = response.get_json()
            if job["status"] in {"succeeded", "failed"}:
                return job
            time.sleep(0.02)
        self.fail(f"Job {job_id} did not finish in time")

    def test_register_display_and_release_are_bound_to_session(self):
        response = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(oriented_jpeg_bytes()), "photo.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 201, response.get_json())
        source = response.get_json()
        self.assertEqual((source["width"], source["height"]), (20, 32))

        display = self.client.get(source["display_url"])
        self.assertEqual(display.status_code, 200)
        self.assertEqual(display.mimetype, "image/png")
        with Image.open(io.BytesIO(display.data)) as image:
            self.assertEqual(image.size, (20, 32))
        display.close()

        another_client = app.test_client()
        self.assertEqual(another_client.get(source["display_url"]).status_code, 404)
        self.assertEqual(another_client.delete(f"/api/preview-sources/{source['source_id']}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/preview-sources/{source['source_id']}").status_code, 204)
        self.assertEqual(self.client.get(source["display_url"]).status_code, 404)

    def test_rejects_non_images_before_returning_source_id(self):
        response = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(b"not an image"), "photo.jpg")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.get_json())

    def test_generate_reuses_staged_source_without_an_image_multipart_part(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "staged.png")},
            content_type="multipart/form-data",
        )
        source_id = upload.get_json()["source_id"]
        preview = self.client.post("/api/previews/metadata", json={
            "source_id": source_id,
            "settings": {
                "overlayStyle": "card", "themeTone": "linen-light",
                "showGpsCoordinates": True, "showColorStrip": True,
                "address": "", "latitude": "0", "longitude": "0",
                "photoName": "Staged", "aspectRatio": "Default",
            },
        })
        self.assertEqual(preview.status_code, 200, preview.get_json(silent=True))
        fits_after_preview = preview_analysis_cache.metrics["palette_fits"]
        response = self.client.post(
            "/process-image",
            data={"payload": json.dumps({"sourceId": source_id, "clientImageId": "staged-client", "photoName": "Staged", "latitude": "0", "longitude": "0", "overlayStyle": "card"})},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 202, response.get_json())
        self.assertEqual(self.client.delete(f"/api/preview-sources/{source_id}").status_code, 204)
        job = self.await_job(response.get_json()["id"])
        self.assertEqual(job["status"], "succeeded", job["error"])
        self.assertEqual(job["outputs"][0]["client_image_id"], "staged-client")
        self.assertEqual(job["outputs"][0]["metadata_options"]["overlayStyle"], "card")
        self.assertEqual(job["outputs"][0]["photo_title"], "Staged")
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"], fits_after_preview, "Generate reuses the palette fit from the live preview.")
        self.assertNotIn("output_path", job["outputs"][0])
        download = self.client.get(f"/download/{job['id']}/{job['outputs'][0]['output_filename']}")
        try:
            self.assertEqual(download.status_code, 200)
            self.assertTrue(download.data, "Job-owned output remains downloadable after the staged source is released.")
        finally:
            download.close()

    def test_export_survives_preview_source_expiry_after_job_admission(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "expiring-staged.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())
        source_id = upload.get_json()["source_id"]
        source = preview_source_store._sources[source_id]
        original_clock = preview_source_store._clock

        worker_started = threading.Event()
        resume_worker = threading.Event()
        with self.client.session_transaction() as flask_session:
            workspace_id = flask_session["preview_workspace_id"]

        from services.job_workers import process_metadata_images as render_job

        def pause_then_render(job_id, upload_folder, items):
            worker_started.set()
            if not resume_worker.wait(timeout=10):
                raise TimeoutError("Timed out waiting to resume the export worker.")
            return render_job(job_id, upload_folder, items)

        try:
            with patch("services.job_workers.process_metadata_images", side_effect=pause_then_render):
                response = self.client.post(
                    "/process-image",
                    data={
                        "payload": json.dumps({
                            "sourceId": source_id,
                            "clientImageId": "expiry-during-export",
                            "photoName": "Expiry test",
                            "latitude": "0",
                            "longitude": "0",
                            "overlayStyle": "card",
                        }),
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 202, response.get_json())
                job_id = response.get_json()["id"]
                self.assertTrue(worker_started.wait(timeout=10), "The export worker did not start.")
                self.assertTrue(source.original_path.is_file())

                # The request has copied the original into job-owned storage and
                # released its source lease. Advance the store clock while the
                # export worker is paused, then run the normal expiry sweep.
                preview_source_store._clock = lambda: source.expires_at + 1
                with preview_source_store._lock:
                    preview_source_store._expire_idle_sources()
                self.assertFalse(source.directory.exists(), "The preview source should expire during export.")
                with self.assertRaises(PreviewSourceNotFound):
                    with preview_source_store.lease(source_id, workspace_id):
                        pass

                resume_worker.set()
                job = self.await_job(job_id)
                self.assertEqual(job["status"], "succeeded", job["error"])
                output = job["outputs"][0]
                download = self.client.get(f"/download/{job_id}/{output['output_filename']}")
                try:
                    self.assertEqual(download.status_code, 200)
                    self.assertTrue(download.data)
                finally:
                    download.close()
        finally:
            resume_worker.set()
            preview_source_store._clock = original_clock

    def test_mixed_batch_keeps_manifest_order_for_staged_and_uploaded_sources(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(png_bytes((240, 20, 20))), "staged.png")},
            content_type="multipart/form-data",
        )
        source_id = upload.get_json()["source_id"]
        payload = {"images": [
            {"sourceId": source_id, "clientImageId": "staged", "latitude": "0", "longitude": "0", "overlayStyle": "film"},
            {"fileIndex": 0, "clientImageId": "new-upload", "latitude": "0", "longitude": "0", "overlayStyle": "overlay"},
        ]}
        with patch("services.job_artifacts.save_staged_source", wraps=save_staged_source) as staged_copy:
            response = self.client.post(
                "/process-images",
                data={
                    "images": (io.BytesIO(png_bytes((20, 20, 240))), "new.png"),
                    "payload": json.dumps(payload),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 202, response.get_json())
        self.assertEqual(staged_copy.call_count, 1, "Only the staged manifest entry is copied into job storage.")
        job = self.await_job(response.get_json()["id"])
        self.assertEqual(job["status"], "succeeded", job["error"])
        self.assertEqual([output["client_image_id"] for output in job["outputs"]], ["staged", "new-upload"])
        self.assertEqual([output["metadata_options"]["overlayStyle"] for output in job["outputs"]], ["film", "overlay"])
        pixels = []
        for output, image_url in zip(job["outputs"], job["image_urls"]):
            image_response = self.client.get(image_url)
            try:
                self.assertEqual(image_response.status_code, 200)
                with Image.open(io.BytesIO(image_response.data)) as image:
                    pixels.append(image.convert("RGB").getpixel((image.width // 2, image.height // 2)))
            finally:
                image_response.close()
        self.assertGreater(pixels[0][0], pixels[0][2])
        self.assertGreater(pixels[1][2], pixels[1][0])

    def test_mixed_batch_transfer_failure_removes_partial_job_and_releases_lease(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(png_bytes((240, 20, 20))), "staged.png")},
            content_type="multipart/form-data",
        )
        source = upload.get_json()
        created_jobs = []
        original_create = job_store.create_job

        def record_create(**kwargs):
            job = original_create(**kwargs)
            created_jobs.append(job["id"])
            return job

        payload = {"images": [
            {"fileIndex": 0, "clientImageId": "fresh", "latitude": "0", "longitude": "0"},
            {"sourceId": source["source_id"], "clientImageId": "staged", "latitude": "0", "longitude": "0"},
        ]}
        with patch.object(job_store, "create_job", side_effect=record_create), \
             patch("services.job_artifacts.save_staged_source", side_effect=OSError("simulated second-item transfer failure")), \
             patch.object(app_module.job_queue, "submit_metadata_job") as enqueue:
            response = self.client.post(
                "/process-images",
                data={
                    "images": (io.BytesIO(png_bytes((20, 20, 240))), "fresh.png"),
                    "payload": json.dumps(payload),
                },
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(len(created_jobs), 1)
        self.assertFalse(job_store.job_path(created_jobs[0]).exists())
        self.assertFalse((STATIC_UPLOAD_ROOT / created_jobs[0]).exists())
        enqueue.assert_not_called()
        display = self.client.get(source["display_url"])
        try:
            self.assertEqual(display.status_code, 200, "The staged-source lease is released after failure.")
        finally:
            display.close()

    def test_generate_rejects_missing_or_foreign_staged_source_before_job_creation(self):
        before_jobs = len(list(job_store.root.glob("*.json")))
        response = self.client.post(
            "/process-image",
            data={"payload": json.dumps({"sourceId": "a" * 32, "address": "Nowhere"})},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 404, response.get_json())
        self.assertEqual(len(list(job_store.root.glob("*.json"))), before_jobs)

    def test_palette_preview_and_generate_reuse_the_same_cached_fit_with_equal_tiles(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(high_entropy_png_bytes()), "palette.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201)
        source_id = upload.get_json()["source_id"]
        before = preview_analysis_cache.metrics["palette_fits"]
        preview = self.client.post("/api/previews/palette", json={"source_id": source_id, "count": 32})
        self.assertEqual(preview.status_code, 200, preview.get_json())
        colors = preview.get_json()["palette"]
        self.assertEqual(len(colors), 32)
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"] - before, 1)

        cached = self.client.post("/api/previews/palette", json={"source_id": source_id, "count": 32})
        self.assertEqual(cached.get_json()["palette"], colors)
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"] - before, 1)

        generated = self.client.post(
            "/api/palette",
            data={"source_id": source_id, "num_colors": "32", "clientImageId": "palette-source"},
            content_type="multipart/form-data",
        )
        self.assertEqual(generated.status_code, 200, generated.get_json())
        job = generated.get_json()
        self.assertEqual(job["palette"], colors)
        self.assertEqual(job["outputs"][0]["client_image_id"], "palette-source")
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"] - before, 1)
        download = self.client.get(job["image_urls"][0])
        try:
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.mimetype, "image/png")
            with Image.open(io.BytesIO(download.data)) as palette_image:
                self.assertEqual(palette_image.size, (6400, 200))
                for index, color in enumerate(colors):
                    expected_rgb = tuple(int(color["hex"][offset:offset + 2], 16) for offset in (1, 3, 5))
                    tile = palette_image.crop((index * 200, 0, (index + 1) * 200, 200))
                    self.assertEqual(tile.getpixel((0, 0)), expected_rgb)
                    self.assertIsNone(ImageChops.difference(tile, Image.new("RGB", tile.size, expected_rgb)).getbbox())
        finally:
            download.close()

    def test_qr_staged_reference_reuses_the_palette_preview_fit(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "reference.png")},
            content_type="multipart/form-data",
        )
        source_id = upload.get_json()["source_id"]
        before = preview_analysis_cache.metrics["palette_fits"]
        palette_preview = self.client.post("/api/previews/palette", json={"source_id": source_id, "count": 7})
        self.assertEqual(palette_preview.status_code, 200, palette_preview.get_json())
        expected_palette = [color["hex"] for color in palette_preview.get_json()["palette"]]
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"] - before, 1)

        qr = self.client.post("/api/qr-code", data={
            "url": "https://example.com/live-preview",
            "reference_source_id": source_id,
            "format": "png",
            "transparent_background": "false",
        }, content_type="multipart/form-data")
        self.assertEqual(qr.status_code, 200, qr.get_json())
        self.assertEqual(qr.get_json()["palette"], expected_palette)
        self.assertTrue(qr.get_json()["image_data_url"].startswith("data:image/png;base64,"))
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"] - before, 1)

        invalid = self.client.post("/api/qr-code", data={
            "url": "not a URL",
            "reference_source_id": source_id,
        }, content_type="multipart/form-data")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(preview_analysis_cache.metrics["palette_fits"] - before, 1)

    def test_fully_transparent_staged_qr_reference_uses_fallback_colors(self):
        transparent = Image.new("RGBA", (12, 12), (190, 20, 40, 0))
        content = io.BytesIO()
        transparent.save(content, format="PNG")
        image_bytes = content.getvalue()
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(image_bytes), "transparent.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())

        direct = self.client.post("/api/qr-code", data={
            "url": "https://example.org/transparent",
            "reference_image": (io.BytesIO(image_bytes), "transparent.png"),
        }, content_type="multipart/form-data")
        staged = self.client.post("/api/qr-code", data={
            "url": "https://example.org/transparent",
            "reference_source_id": upload.get_json()["source_id"],
        }, content_type="multipart/form-data")

        self.assertEqual(direct.status_code, 200, direct.get_json())
        self.assertEqual(staged.status_code, 200, staged.get_json())
        self.assertEqual(staged.get_json()["color_source"], "fallback")
        self.assertEqual(staged.get_json()["foreground"], direct.get_json()["foreground"])
        self.assertEqual(staged.get_json()["background"], direct.get_json()["background"])

    def test_browser_unsupported_tiff_has_a_server_display_preview(self):
        source_image = Image.new("RGB", (20, 12), (45, 90, 120))
        payload = io.BytesIO()
        source_image.save(payload, format="TIFF")
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(payload.getvalue()), "unsupported-in-browser.tiff")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())

        display = self.client.get(upload.get_json()["display_url"])
        try:
            self.assertEqual(display.status_code, 200)
            self.assertEqual(display.mimetype, "image/png")
            with Image.open(io.BytesIO(display.data)) as image:
                self.assertEqual(image.size, (20, 12))
        finally:
            display.close()

    def test_cached_metadata_render_runs_while_palette_slot_is_busy(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "metadata.png")},
            content_type="multipart/form-data",
        )
        source_id = upload.get_json()["source_id"]
        display = self.client.get(upload.get_json()["display_url"])
        self.assertEqual(display.status_code, 200)
        display.close()
        palette = self.client.post("/api/previews/palette", json={"source_id": source_id, "count": 6})
        self.assertEqual(palette.status_code, 200)

        self.assertTrue(preview_compute_slot.acquire(blocking=False))
        try:
            response = self.client.post("/api/previews/metadata", json={
                "source_id": source_id,
                "revision": 2,
                "settings": {
                    "overlayStyle": "card",
                    "address": "Test Place",
                    "latitude": "0",
                    "longitude": "0",
                    "showColorStrip": True,
                },
            })
        finally:
            preview_compute_slot.release()

        self.assertEqual(response.status_code, 200)

    def test_cold_staged_metadata_generate_admits_before_palette_fit(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "cold-generate.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())
        source_id = upload.get_json()["source_id"]
        fit_started = threading.Event()
        resume_fit = threading.Event()

        from services import image_upload_service

        original_fit = image_upload_service.extract_dominant_palette

        def blocked_fit(photo, count):
            fit_started.set()
            if not resume_fit.wait(timeout=10):
                raise TimeoutError("Timed out waiting to resume the export palette fit.")
            return original_fit(photo, count)

        response_future = None
        job_id = None
        try:
            with patch.object(image_upload_service, "extract_dominant_palette", side_effect=blocked_fit):
                with ThreadPoolExecutor(max_workers=1) as requests:
                    response_future = requests.submit(
                        self.client.post,
                        "/process-image",
                        data={"payload": json.dumps({
                            "sourceId": source_id,
                            "photoName": "Cold staged render",
                            "latitude": "0",
                            "longitude": "0",
                            "overlayStyle": "card",
                        })},
                        content_type="multipart/form-data",
                    )
                    self.assertTrue(fit_started.wait(timeout=10), "The queued export did not start its cold fit.")
                    try:
                        response = response_future.result(timeout=1)
                    finally:
                        resume_fit.set()
                    self.assertEqual(response.status_code, 202, response.get_json())
                    job_id = response.get_json()["id"]
                    job = self.await_job(job_id)
                    self.assertEqual(job["status"], "succeeded", job["error"])
                    self.assertEqual(job["outputs"][0]["metadata_options"]["overlayStyle"], "card")
        finally:
            resume_fit.set()
            if job_id:
                job_store.delete_job(job_id)
                import shutil
                shutil.rmtree(STATIC_UPLOAD_ROOT / job_id, ignore_errors=True)

    def test_metadata_previews_reuse_analysis_and_do_not_create_jobs(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "colors.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())
        source = upload.get_json()
        before_metrics = preview_analysis_cache.metrics
        before_jobs = len(list(job_store.root.glob("*.json")))

        def render(style, **changes):
            settings = {
                "overlayStyle": style,
                "themeTone": "linen-light",
                "showGpsCoordinates": True,
                "showColorStrip": True,
                "aspectRatio": "Default",
                "photoName": "Preview title",
                "address": "",
                "latitude": "",
                "longitude": "",
            } | changes
            response = self.client.post(
                "/api/previews/metadata",
                json={"source_id": source["source_id"], "revision": f"revision-{style}", "settings": settings},
            )
            self.assertEqual(response.status_code, 200, response.get_json(silent=True))
            self.assertEqual(response.mimetype, "image/jpeg")
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            image = Image.open(io.BytesIO(response.data))
            self.assertLessEqual(max(image.size), 1200)
            self.assertEqual(response.headers["X-Preview-Source"], source["source_id"])
            image.close()
            response.close()

        render("film", showColorStrip=False)
        self.assertEqual(
            preview_analysis_cache.metrics["palette_fits"] - before_metrics["palette_fits"],
            0,
            "A hidden strip skips palette fitting on a cold preview.",
        )
        render("card")
        render("overlay")
        render("film", showColorStrip=False, themeTone="slate-dark")
        after_metrics = preview_analysis_cache.metrics
        self.assertEqual(after_metrics["metadata_extractions"] - before_metrics["metadata_extractions"], 1)
        self.assertEqual(after_metrics["analysis_samples"] - before_metrics["analysis_samples"], 1)
        self.assertEqual(after_metrics["palette_fits"] - before_metrics["palette_fits"], 1)
        self.assertEqual(len(list(job_store.root.glob("*.json"))), before_jobs)

    def test_metadata_preview_tracks_downscaled_exports_across_styles_themes_and_ratio_padding(self):
        photo = Image.new("RGB", (1200, 800), "#31566c")
        draw = ImageDraw.Draw(photo)
        colors = [(25, 80, 140), (220, 45, 35), (35, 170, 70), (235, 190, 30), (120, 50, 170), (20, 160, 180)]
        for index, color in enumerate(colors):
            draw.rectangle((index * 200, 0, (index + 1) * 200 - 1, photo.height - 1), fill=color)
        image_bytes = io.BytesIO()
        photo.save(image_bytes, format="PNG")
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(image_bytes.getvalue()), "sparse-fixture.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(upload.status_code, 201, upload.get_json())
        source_id = upload.get_json()["source_id"]
        with self.client.session_transaction() as flask_session:
            workspace_id = flask_session["preview_workspace_id"]

        with preview_source_store.lease(source_id, workspace_id) as source:
            with Image.open(source.original_path) as opened:
                full_photo = ImageOps.exif_transpose(opened).copy()
            metadata = preview_analysis_cache.metadata(source, 0, 0)
            for style in ("original", "card", "overlay", "film"):
                for theme in ("linen-light", "slate-dark"):
                    for ratio_label, ratio in (("Default", None), ("4:5", (4, 5))):
                        settings = {
                            "overlayStyle": style,
                            "themeTone": theme,
                            "showGpsCoordinates": True,
                            "showColorStrip": True,
                            "aspectRatio": ratio_label,
                            "photoName": "A very long title for composition parity testing",
                            "address": "Reference Place",
                            "latitude": "0",
                            "longitude": "0",
                        }
                        response = self.client.post(
                            "/api/previews/metadata",
                            json={"source_id": source_id, "revision": f"{style}-{theme}-{ratio_label}", "settings": settings},
                        )
                        self.assertEqual(response.status_code, 200, response.get_json(silent=True))
                        with Image.open(io.BytesIO(response.data)) as actual:
                            actual = actual.convert("RGB")
                            self.assertLessEqual(max(actual.size), 1200)
                            palette = preview_analysis_cache.palette(
                                source,
                                original_style=style == "original",
                                count=7 if style == "original" else 6,
                            )
                            expected_full = process_prepared_image(
                                full_photo,
                                metadata,
                                palette,
                                photo_title=settings["photoName"],
                                location_label=settings["address"],
                                original_filename="sparse-fixture.png",
                                print_aspect_ratio=ratio,
                                render_options=MetadataRenderOptions(
                                    style, theme, settings["showGpsCoordinates"], settings["showColorStrip"],
                                ),
                            )
                            expected_full.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
                            self.assertLessEqual(abs(actual.width - expected_full.width), 1, (style, theme, ratio_label))
                            self.assertLessEqual(abs(actual.height - expected_full.height), 1, (style, theme, ratio_label))
                            expected_full = expected_full.resize(actual.size, Image.Resampling.LANCZOS)
                            difference = ImageChops.difference(actual, expected_full)
                            mean_error = sum(ImageStat.Stat(difference).mean) / 3
                            self.assertLess(mean_error, 8, (style, theme, ratio_label, mean_error))
                        response.close()
            full_photo.close()

    def test_extreme_preview_ratio_is_bounded_without_padding_allocation(self):
        upload = self.client.post(
            "/api/preview-sources",
            data={"image": (io.BytesIO(colorful_png_bytes()), "colors.png")},
            content_type="multipart/form-data",
        )
        source = upload.get_json()
        response = self.client.post(
            "/api/previews/metadata",
            json={
                "source_id": source["source_id"],
                "settings": {
                    "overlayStyle": "overlay",
                    "showColorStrip": False,
                    "aspectRatio": "100000:1",
                },
            },
        )
        self.assertEqual(response.status_code, 200, response.get_json(silent=True))
        with Image.open(io.BytesIO(response.data)) as image:
            self.assertLessEqual(max(image.size), 1200)
            self.assertLessEqual(image.width * image.height, 1200 * 1200)


if __name__ == "__main__":
    unittest.main()
