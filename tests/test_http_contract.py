"""Transport contract characterization against the isolated Flask factory."""

from __future__ import annotations

import base64
from collections import Counter
from contextlib import redirect_stdout
import io
import time
import unittest
import zipfile

from PIL import Image

from contracts.cases import (
    GET_ROUTE_CASES,
    KNOWN_BASELINE_DELTAS,
    NEGATIVE_CASES,
    ROUTE_CASES,
    STATIC_UI_FILES,
    TRAILING_SLASH_CASES,
    FilePart,
    FormPart,
    batch_metadata_parts,
    border_parts,
    invalid_batch_index_parts,
    invalid_border_parts,
    invalid_metadata_parts,
    job_route_path,
    json_error_shape,
    palette_export_parts,
    png_bytes,
    single_metadata_parts,
    source_route_path,
)
from contracts.flask_client import FlaskContractApp


class HttpContractTests(unittest.TestCase):
    """Run the same public cases with any adapter implementing ContractHarness.

    A candidate factory can subclass this test class and override
    create_contract_harness while keeping the shared route cases unchanged.
    """

    def create_contract_harness(self, *, metrics_enabled: bool = False):
        return FlaskContractApp(metrics_enabled=metrics_enabled)

    def setUp(self):
        self._captured_app_output = io.StringIO()
        self._stdout_redirect = redirect_stdout(self._captured_app_output)
        self._stdout_redirect.__enter__()
        self.addCleanup(self._stdout_redirect.__exit__, None, None, None)
        self.fixture = self.create_contract_harness()
        self.addCleanup(self.fixture.close)
        self.client = self.fixture.session
        self._saved_job = None
        self._source = None
        self._expired_job = None

    def saved_job(self):
        if self._saved_job is None:
            response = self.client.request(
                "POST",
                "/api/palette",
                form_parts=palette_export_parts(),
            )
            self.assertEqual(response.status, 200)
            self.assertIsInstance(response.json, dict)
            self.assertEqual(response.json.get("status"), "succeeded")
            self.assertEqual(len(response.json.get("outputs", [])), 1)
            self._saved_job = response.json
        return self._saved_job

    def register_source(self):
        if self._source is None:
            response = self.client.request(
                "POST",
                "/api/preview-sources",
                form_parts=[
                    FilePart(
                        "image",
                        "synthetic-source.png",
                        png_bytes((60, 130, 210), size=(8, 8), patterned=True),
                    ),
                ],
            )
            self.assertEqual(response.status, 201)
            self.assertIsInstance(response.json, dict)
            self._source = response.json
        return self._source

    def dominant_photo_color(self, url: str) -> str:
        response = self.client.request("GET", url)
        self.assertEqual(response.status, 200)
        with Image.open(io.BytesIO(response.body)) as decoded:
            pixels = list(decoded.convert("RGB").getdata())
        counts = Counter(
            "red" if red > blue * 2 else "blue" if blue > red * 2 else "other"
            for red, _green, blue in pixels
        )
        self.assertGreater(counts["red"] + counts["blue"], 0)
        return "red" if counts["red"] > counts["blue"] else "blue"

    def wait_for_job(self, job_id: str):
        deadline = time.monotonic() + 12
        last_status = None
        while time.monotonic() < deadline:
            response = self.client.request("GET", f"/api/jobs/{job_id}")
            if response.status != 200 or not isinstance(response.json, dict):
                self.fail("Submitted job did not return its status contract")
            last_status = response.json
            if last_status.get("status") in {"succeeded", "failed"}:
                return last_status
            time.sleep(0.02)
        self.fail(f"Submitted job did not finish; last status was {last_status.get('status')}")

    def assert_json_error(self, response):
        self.assertEqual((response.header("content-type") or "").split(";", 1)[0], "application/json")
        self.assertTrue(json_error_shape(response.json))
        self.assertNotIn(b"Traceback", response.body)

    def test_route_map_matches_all_25_explicit_pairs(self):
        denied_by_default = {
            (case.method, case.path)
            for case in ROUTE_CASES
            if case.intent == "intentional default denial"
        }
        self.assertEqual(denied_by_default, {("GET", "/__test__/preview-metrics")})
        expected = {(case.method, case.path) for case in ROUTE_CASES} - denied_by_default
        actual = self.fixture.registered_route_pairs()

        self.assertEqual(len(ROUTE_CASES), 25)
        self.assertEqual(len(expected), 24)
        self.assertEqual(len(KNOWN_BASELINE_DELTAS), 2)
        self.assertEqual(actual, expected)
        self.assertEqual(
            {case.method for case in ROUTE_CASES if case.path == "/palette"},
            {"GET", "POST"},
        )
        baseline_deltas = {
            (method, path, status) for method, path, status, _reason in KNOWN_BASELINE_DELTAS
        }
        self.assertIn(("POST", "/api/qr-code", 400), baseline_deltas)
        self.assertIn(
            (
                "GET",
                "/static/uploads/jobs/<job_id>/<path:filename>/",
                200,
            ),
            baseline_deltas,
        )

    def test_shell_health_static_ui_and_missing_build_contracts(self):
        shell_paths = ("/", "/metadata", "/border", "/palette", "/qr-code", "/results/contract-saved-link")
        for path in shell_paths:
            with self.subTest(path=path):
                response = self.client.request("GET", path)
                self.assertEqual(response.status, 200)
                self.assertIn("text/html", response.header("content-type") or "")
                self.assertEqual(response.header("cache-control"), "no-store")
                self.assertIn(b'<div id="root"></div>', response.body)

        health = self.client.request("GET", "/healthz")
        self.assertEqual(health.status, 200)
        self.assertEqual(health.json, {"status": "ok"})
        self.assertEqual((health.header("content-type") or "").split(";", 1)[0], "application/json")

        legacy_results = self.client.request("GET", "/results")
        self.assertEqual(legacy_results.status, 302)
        self.assertEqual(legacy_results.header("location"), "/")

        for path, expected_type in STATIC_UI_FILES:
            with self.subTest(asset=path):
                asset = self.client.request("GET", path)
                self.assertEqual(asset.status, 200)
                self.assertTrue(asset.body)
                self.assertTrue((asset.header("content-type") or "").startswith(expected_type))
        self.assertEqual(self.client.request("GET", "/static/ui/not-built.js").status, 404)

        self.fixture.remove_ui_shell()
        missing = self.client.request("GET", "/")
        self.assertEqual(missing.status, 503)
        self.assertIn(b"frontend build is missing", missing.body)
        self.assertEqual(self.client.request("GET", "/healthz").status, 200)

    def test_test_metrics_are_denied_by_default_and_available_only_when_enabled(self):
        denied = self.client.request("GET", "/__test__/preview-metrics")
        self.assertEqual(denied.status, 404)

        metrics_app = self.create_contract_harness(metrics_enabled=True)
        try:
            self.assertIn(
                ("GET", "/__test__/preview-metrics"),
                metrics_app.registered_route_pairs(),
            )
            response = metrics_app.session.request("GET", "/__test__/preview-metrics")
            self.assertEqual(response.status, 200)
            self.assertEqual((response.header("content-type") or "").split(";", 1)[0], "application/json")
            self.assertTrue({"sources", "analysis", "jobs"}.issubset(response.json))
            head = metrics_app.session.request("HEAD", "/__test__/preview-metrics")
            self.assertEqual(head.status, 200)
            self.assertEqual(head.body, b"")
        finally:
            metrics_app.close()

    def test_saved_job_status_download_archive_and_legacy_preview_fallback(self):
        job = self.saved_job()
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(len(job["outputs"]), 1)
        self.assertEqual(job["status_url"], f"/api/jobs/{job['id']}")
        self.assertEqual(job["results_page_url"], f"/results/{job['id']}")
        self.assertTrue(all(url.startswith("/") for url in job["image_urls"]))
        self.assertTrue(all(url.startswith("/") for url in job["preview_urls"]))

        status = self.client.request("GET", job["status_url"])
        self.assertEqual(status.status, 200)
        self.assertEqual(status.json["id"], job["id"])
        self.assertEqual(status.json["status"], "succeeded")
        self.assertEqual(
            [item["client_image_id"] for item in status.json["outputs"]],
            [item["client_image_id"] for item in job["outputs"]],
        )

        filename = job["download_filenames"][0]
        download = self.client.request("GET", f"/download/{job['id']}/{filename}")
        self.assertEqual(download.status, 200)
        self.assertIn("attachment", download.header("content-disposition") or "")
        self.assertTrue((download.header("content-type") or "").startswith("image/png"))
        with Image.open(io.BytesIO(download.body)) as decoded:
            decoded.load()
            self.assertEqual(decoded.format, "PNG")
            self.assertGreater(decoded.width, 0)
            self.assertGreater(decoded.height, 0)

        asset = self.client.request("GET", job["image_urls"][0])
        self.assertEqual(asset.status, 200)
        self.assertTrue((asset.header("content-type") or "").startswith("image/png"))
        self.assertEqual(asset.body, download.body)

        archive_response = self.client.request("GET", f"/download-all/{job['id']}")
        self.assertEqual(archive_response.status, 200)
        self.assertTrue((archive_response.header("content-type") or "").startswith("application/zip"))
        with zipfile.ZipFile(io.BytesIO(archive_response.body)) as archive:
            self.assertEqual(archive.namelist(), job["download_filenames"])
            self.assertEqual(archive.read(archive.namelist()[0]), download.body)

        # Historical records may not include preview_filename. The public preview
        # URL falls back to the declared output filename without exposing paths.
        self.fixture.remove_preview_fields(job["id"])
        legacy_public = self.client.request("GET", job["status_url"])
        self.assertEqual(legacy_public.status, 200)
        self.assertEqual(legacy_public.json["preview_urls"], legacy_public.json["image_urls"])

    def test_empty_saved_job_archive_redirects_to_results(self):
        job_id = self.fixture.create_empty_succeeded_job()
        response = self.client.request("GET", f"/download-all/{job_id}")
        self.assertEqual(response.status, 302)
        self.assertEqual(response.header("location"), f"/results/{job_id}")

    def test_single_and_batch_metadata_forms_keep_order_and_public_urls(self):
        single_response = self.client.request(
            "POST",
            "/process-image",
            form_parts=single_metadata_parts(),
        )
        self.assertEqual(single_response.status, 202)
        self.assertEqual((single_response.header("content-type") or "").split(";", 1)[0], "application/json")
        self.assertTrue(single_response.json["status_url"].startswith("/api/jobs/"))
        single = self.wait_for_job(single_response.json["id"])
        self.assertEqual(single["status"], "succeeded")
        self.assertEqual([item["client_image_id"] for item in single["outputs"]], ["single-order"])

        batch_response = self.client.request(
            "POST",
            "/process-images",
            form_parts=batch_metadata_parts(),
        )
        self.assertEqual(batch_response.status, 202)
        batch = self.wait_for_job(batch_response.json["id"])
        self.assertEqual(batch["status"], "succeeded")
        self.assertEqual(
            [item["client_image_id"] for item in batch["outputs"]],
            ["blue-first", "red-second"],
        )
        self.assertEqual(
            [self.dominant_photo_color(url) for url in batch["image_urls"]],
            ["blue", "red"],
        )

    def test_border_submission_preserves_order_and_pixels(self):
        response = self.client.request("POST", "/white-border", form_parts=border_parts())
        self.assertEqual(response.status, 202)
        job = self.wait_for_job(response.json["id"])
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(
            [item["client_image_id"] for item in job["outputs"]],
            ["border-left", "border-right"],
        )
        self.assertEqual(
            [self.dominant_photo_color(url) for url in job["image_urls"]],
            ["red", "blue"],
        )

    def test_location_json_envelope_uses_the_fake_provider(self):
        found = self.client.request(
            "POST",
            "/api/location/resolve",
            json_body={"address": "synthetic place"},
        )
        self.assertEqual(found.status, 200)
        self.assertEqual(set(found.json), {"latitude", "longitude"})
        self.assertEqual(found.json, {"latitude": 37.25, "longitude": -121.875})


    def test_preview_source_cookie_isolation_binary_headers_and_release(self):
        source = self.register_source()
        self.assertEqual(source["display_url"], f"/api/preview-sources/{source['source_id']}/display")
        # A fresh cookie jar cannot access the handle owned by the registering client.
        display = self.client.request("GET", source["display_url"])
        self.assertEqual(display.status, 200)
        self.assertTrue((display.header("content-type") or "").startswith("image/png"))
        self.assertEqual(display.header("x-content-type-options"), "nosniff")
        self.assertIn("no-store", display.header("cache-control") or "")
        with Image.open(io.BytesIO(display.body)) as decoded:
            decoded.load()
            self.assertEqual((decoded.width, decoded.height), (source["width"], source["height"]))

        foreign_session = self.fixture.new_session()
        foreign_display = foreign_session.request("GET", source["display_url"])
        self.assertEqual(foreign_display.status, 404)
        self.assert_json_error(foreign_display)

        released = self.client.request("DELETE", f"/api/preview-sources/{source['source_id']}")
        self.assertEqual(released.status, 204)
        self.assertEqual(released.body, b"")
        repeated = self.client.request("DELETE", f"/api/preview-sources/{source['source_id']}")
        self.assertEqual(repeated.status, 404)
        self.assert_json_error(repeated)

    def test_preview_binary_json_and_palette_contracts(self):
        source = self.register_source()
        metadata = self.client.request(
            "POST",
            "/api/previews/metadata",
            json_body={
                "source_id": source["source_id"],
                "revision": "contract-revision-1",
                "settings": {},
            },
        )
        self.assertEqual(metadata.status, 200)
        self.assertTrue((metadata.header("content-type") or "").startswith("image/jpeg"))
        self.assertEqual(metadata.header("x-preview-revision"), "contract-revision-1")
        self.assertEqual(metadata.header("x-preview-source"), source["source_id"])
        self.assertEqual(metadata.header("x-content-type-options"), "nosniff")
        with Image.open(io.BytesIO(metadata.body)) as decoded:
            decoded.load()
            self.assertEqual(decoded.format, "JPEG")

        palette = self.client.request(
            "POST",
            "/api/previews/palette",
            json_body={"source_id": source["source_id"], "count": 3},
        )
        self.assertEqual(palette.status, 200)
        self.assertEqual(palette.json["source_id"], source["source_id"])
        self.assertEqual(palette.json["count"], 3)
        self.assertIsInstance(palette.json["palette"], list)


    def test_legacy_palette_form_redirect(self):
        success = self.client.request(
            "POST",
            "/palette",
            form_parts=[
                FormPart("num_colors", "3"),
                FilePart(
                    "image",
                    "synthetic-legacy-palette.png",
                    png_bytes((210, 80, 35), size=(24, 16), patterned=True),
                ),
            ],
        )
        self.assertEqual(success.status, 302)
        location = success.header("location") or ""
        self.assertRegex(location, r"^/results/[a-f0-9]{32}$")
        result_page = self.client.request("GET", location)
        self.assertEqual(result_page.status, 200)
        self.assertEqual(result_page.header("cache-control"), "no-store")

    def test_qr_json_and_binary_properties(self):
        generated = self.client.request(
            "POST",
            "/api/qr-code",
            form_parts=[FormPart("url", "https://example.invalid/synthetic?item=1#part")],
        )
        self.assertEqual(generated.status, 200)
        self.assertEqual((generated.header("content-type") or "").split(";", 1)[0], "application/json")
        payload = generated.json
        self.assertEqual(payload["mime_type"], "image/png")
        self.assertEqual(payload["filename"], "qr-code.png")
        self.assertTrue(payload["image_data_url"].startswith("data:image/png;base64,"))
        image_bytes = base64.b64decode(payload["image_data_url"].split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(image_bytes)) as decoded:
            decoded.load()
            self.assertEqual(decoded.format, "PNG")
            self.assertEqual((decoded.width, decoded.height), (payload["width"], payload["height"]))

    def _negative_response(self, case):
        kind = case.request_kind
        path = case.path
        session = self.client
        source = None

        if kind in {"unknown_job", "unknown_download", "unknown_archive"}:
            path = job_route_path(
                path,
                job_id="contract-missing-job",
                filename="contract-missing-file.png",
            )
        elif kind in {"expired_status", "expired_download", "expired_archive"}:
            if self._expired_job is None:
                self._expired_job = self.saved_job()
                self.fixture.expire_artifacts(self._expired_job["id"])
            path = job_route_path(
                path,
                job_id=self._expired_job["id"],
                filename=self._expired_job["download_filenames"][0],
            )
        elif kind in {"foreign_display", "foreign_release", "busy_metadata_preview"}:
            source = self.register_source()
            path = source_route_path(path, source_id=source["source_id"])
            if kind in {"foreign_display", "foreign_release"}:
                session = self.fixture.new_session()

        if kind == "bad_metadata":
            return session.request("POST", path, form_parts=invalid_metadata_parts())
        if kind == "bad_batch_index":
            return session.request("POST", path, form_parts=invalid_batch_index_parts())
        if kind == "bad_border":
            return session.request("POST", path, form_parts=invalid_border_parts())
        if kind in {"unknown_job", "unknown_download", "unknown_archive",
                    "expired_status", "expired_download", "expired_archive",
                    "foreign_display", "foreign_release", "metrics_disabled"}:
            return session.request(case.method, path)
        if kind == "bad_location":
            return session.request("POST", path, json_body={"address": "   "})
        if kind == "failed_location":
            return session.request("POST", path, json_body={"address": "provider outage fixture"})
        if kind == "bad_legacy_palette":
            return session.request("POST", path, form={"num_colors": "<tag>"})
        if kind == "missing_palette_image":
            return session.request("POST", path, form={"num_colors": "2"})
        if kind == "missing_source_image":
            return session.request("POST", path, form={})
        if kind == "large_source_image":
            large_png = png_bytes((20, 40, 60), size=(96, 96), patterned=True)
            self.assertGreater(len(large_png), 512)
            return session.request(
                "POST",
                path,
                form_parts=[FilePart("image", "synthetic-too-large.png", large_png)],
            )
        if kind == "missing_metadata_source":
            return session.request(
                "POST",
                path,
                json_body={"source_id": "missing-contract-source", "revision": "missing", "settings": {}},
            )
        if kind == "busy_metadata_preview":
            with self.fixture.metadata_preview_busy():
                return session.request(
                    "POST",
                    path,
                    json_body={
                        "source_id": source["source_id"],
                        "revision": "busy-case",
                        "settings": {},
                    },
                )
        if kind == "bad_palette_preview":
            return session.request(
                "POST",
                path,
                json_body={"source_id": "missing-contract-source", "count": 0},
            )
        if kind == "missing_qr_url":
            return session.request("POST", path, form={"url": ""})
        if kind == "large_qr_file":
            return session.request(
                "POST",
                path,
                form_parts=[
                    FormPart("url", "https://example.invalid/oversized-reference"),
                    FilePart(
                        "reference_image",
                        "synthetic-over-limit.bin",
                        b"x" * (10 * 1024 * 1024 + 1),
                        content_type="application/octet-stream",
                    ),
                ],
            )
        if kind == "large_qr_request":
            return session.request(
                "POST",
                path,
                data=b"x" * (10 * 1024 * 1024 + 128 * 1024 + 1),
                content_type="application/octet-stream",
            )
        raise AssertionError("Unknown negative case")

    def test_negative_cases_are_data_driven_with_expected_error_shapes(self):
        self.assertGreaterEqual(len(NEGATIVE_CASES), 20)
        for case in NEGATIVE_CASES:
            with self.subTest(case=case.name):
                response = self._negative_response(case)
                self.assertEqual(response.status, case.expected_status)
                if response.status == 302:
                    self.assertEqual(response.header("location"), "/")
                elif case.request_kind == "metrics_disabled":
                    self.assertIsNone(response.json)
                elif case.request_kind == "bad_legacy_palette":
                    self.assertIn("text/html", response.header("content-type") or "")
                    self.assertIn(b"&lt;tag&gt;", response.body)
                    self.assertNotIn(b"<tag>", response.body)
                else:
                    self.assert_json_error(response)
                if response.status == 429:
                    self.assertEqual(response.header("retry-after"), "1")

    def test_head_options_and_trailing_slash_behavior_for_every_route(self):
        job = self.saved_job()
        source = self.register_source()
        route_values = {
            "job_id": job["id"],
            "source_id": source["source_id"],
            "filename": job["download_filenames"][0],
        }

        def concrete(path):
            path = path.replace("<job_id>", route_values["job_id"])
            path = path.replace("<source_id>", route_values["source_id"])
            path = path.replace("<filename>", route_values["filename"])
            path = path.replace("<path:filename>", route_values["filename"])
            return path

        for route in GET_ROUTE_CASES:
            path = concrete(route.path)
            with self.subTest(head=route.path):
                get_response = self.client.request("GET", path)
                head_response = self.client.request("HEAD", path)
                self.assertEqual(get_response.status, route.success_status)
                self.assertEqual(head_response.status, route.success_status)
                self.assertEqual(head_response.body, b"")
                self.assertEqual(
                    head_response.header("content-type"),
                    get_response.header("content-type"),
                )

        for route in ROUTE_CASES:
            path = concrete(route.path)
            with self.subTest(options=route.method + " " + route.path):
                response = self.client.request("OPTIONS", path)
                expected_options_status = 404 if route.intent == "intentional default denial" else 200
                self.assertEqual(response.status, expected_options_status)
                if expected_options_status == 200:
                    allowed = {item.strip() for item in (response.header("allow") or "").split(",")}
                    self.assertIn(route.method, allowed)

        for method, template in TRAILING_SLASH_CASES:
            path = concrete(template[:-1]) + "/"
            with self.subTest(trailing_slash=method + " " + template):
                response = self.client.request(method, path)
                is_asset_path_converter = (
                    method == "GET"
                    and template == "/static/uploads/jobs/<job_id>/<path:filename>/"
                )
                expected_status = 200 if is_asset_path_converter else 404
                self.assertEqual(response.status, expected_status)
                self.assertFalse(300 <= response.status < 400)
                self.assertIsNone(response.header("location"))

        # The current path converter accepts the slash case listed in KNOWN_BASELINE_DELTAS.
        for path, _content_type in STATIC_UI_FILES:
            with self.subTest(head=path):
                get_response = self.client.request("GET", path)
                head_response = self.client.request("HEAD", path)
                self.assertEqual(get_response.status, 200)
                self.assertEqual(head_response.status, 200)
                self.assertEqual(head_response.body, b"")
                self.assertEqual(head_response.header("content-type"), get_response.header("content-type"))
                options = self.client.request("OPTIONS", path)
                self.assertEqual(options.status, 200)
                self.assertIn("GET", {item.strip() for item in (options.header("allow") or "").split(",")})


if __name__ == "__main__":
    unittest.main()
