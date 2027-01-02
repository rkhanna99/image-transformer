"""Focused public response schema and error-boundary regressions."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from typing import Annotated

from fastapi import APIRouter, Body, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.api.errors import install_error_handlers
from backend.api.presenters import present_job
from backend.main import create_app
from backend.schemas.jobs import ProcessingJob
from services.job_results import JobArtifactsExpired, JobNotFound
from services.previews import PreviewBusy
from services.preview_source_store import PreviewSourceNotFound


PRIVATE_SENTINEL = "LUNA35_PRIVATE_SENTINEL_1a2b3c"


class _ValidationInput(BaseModel):
    model_config = ConfigDict(strict=True)
    count: Annotated[int, Field(strict=True)]


def _job(**overrides):
    job = {
        "id": "a" * 32,
        "type": "metadata",
        "source": "metadata",
        "status": "succeeded",
        "total_items": 1,
        "created_at": "2027-01-01T12:00:00+00:00",
        "updated_at": "2027-01-01T12:00:01+00:00",
        "outputs": [],
        "error": None,
    }
    job.update(overrides)
    return job


def _test_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    return app


class AsgiResponseContractTests(unittest.TestCase):
    def test_candidate_factory_installs_handlers_without_default_routes(self):
        app = create_app()

        self.assertEqual(app.routes, [])
        self.assertIn(RequestValidationError, app.exception_handlers)

    def test_successful_projection_uses_checked_original_and_omits_private_values(self):
        output = {
            "input_filename": f"/private/{PRIVATE_SENTINEL}/original.png",
            "output_filename": "résumé final.png",
            "output_path": f"/private/{PRIVATE_SENTINEL}/output.png",
            "preview_filename": "preview file.png",
            "preview_path": f"/private/{PRIVATE_SENTINEL}/preview.png",
            "client_image_id": None,
            "metadata_options": {
                "overlayStyle": "card",
                "showGpsCoordinates": False,
                "private_path": PRIVATE_SENTINEL,
            },
            "photo_title": "A public title",
            "private_diagnostic": PRIVATE_SENTINEL,
        }
        job = _job(outputs=[output], internal_path=PRIVATE_SENTINEL)
        original = json.loads(json.dumps(job))
        with tempfile.TemporaryDirectory(prefix="luna35-preview-") as root:
            checked_path = Path(root) / "checked-preview.png"
            checked_path.write_bytes(b"synthetic preview")
            calls = []

            def resolve_preview(received_job, received_output):
                calls.append((received_job, received_output))
                return "preview file.png", checked_path

            public = present_job(job, resolve_preview)

        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][0], job)
        self.assertIs(calls[0][1], output)
        self.assertEqual(job, original, "presentation must not mutate historical records")
        self.assertEqual(public["preview_urls"], [
            "/static/uploads/jobs/" + "a" * 32 + "/preview%20file.png"
        ])
        self.assertEqual(public["image_urls"], [
            "/static/uploads/jobs/" + "a" * 32 + "/r%C3%A9sum%C3%A9%20final.png"
        ])
        self.assertEqual(public["download_filenames"], ["résumé final.png"])
        self.assertEqual(public["outputs"], [{
            "input_filename": "original.png",
            "output_filename": "résumé final.png",
            "preview_filename": "preview file.png",
            "client_image_id": None,
            "metadata_options": {
                "overlayStyle": "card",
                "showGpsCoordinates": False,
            },
            "photo_title": "A public title",
        }])
        public_text = json.dumps(public, ensure_ascii=False)
        self.assertNotIn(PRIVATE_SENTINEL, public_text)
        self.assertNotIn(str(checked_path), public_text)

    def test_historical_omissions_and_explicit_nulls_survive_projection(self):
        job = _job(
            status="failed",
            error="Job interrupted by application restart",
            outputs=[{"output_filename": "historical.png", "output_path": PRIVATE_SENTINEL,
                      "client_image_id": None}],
        )

        def should_not_resolve(_job, _output):
            self.fail("failed jobs do not resolve preview files")

        public = present_job(job, should_not_resolve)

        self.assertNotIn("preview_filename", public["outputs"][0])
        self.assertNotIn("photo_title", public["outputs"][0])
        self.assertIsNone(public["outputs"][0]["client_image_id"])
        self.assertEqual(public["error"], "Job interrupted by application restart")
        self.assertEqual(public["preview_urls"], [
            "/static/uploads/jobs/" + "a" * 32 + "/historical.png"
        ])
        self.assertNotIn("output_path", json.dumps(public))

    def test_partial_failed_job_keeps_member_and_url_order_aligned(self):
        job = _job(
            status="failed",
            total_items=3,
            error="A private processing failure",
            outputs=[
                {"output_filename": "first.png", "output_path": PRIVATE_SENTINEL},
                {"output_filename": "second.png", "output_path": PRIVATE_SENTINEL},
            ],
        )

        def should_not_resolve(_job, _output):
            self.fail("failed jobs do not resolve preview files")

        public = present_job(job, should_not_resolve)

        self.assertEqual(
            [output["output_filename"] for output in public["outputs"]],
            ["first.png", "second.png"],
        )
        self.assertEqual(public["download_filenames"], ["first.png", "second.png"])
        self.assertEqual(len(public["preview_urls"]), len(public["image_urls"]))
        self.assertEqual(public["error"], "Unable to process this job. Check the image and settings, then try again.")
        self.assertNotIn(PRIVATE_SENTINEL, json.dumps(public))

    def test_noncanonical_optional_preview_is_left_for_checked_resolver(self):
        output = {
            "output_filename": "validated-output.png",
            "preview_filename": f"/private/{PRIVATE_SENTINEL}/preview.png",
            "output_path": PRIVATE_SENTINEL,
        }
        original_preview_filename = output["preview_filename"]
        job = _job(outputs=[output])
        received = []

        def resolve_preview(received_job, received_output):
            received.append((received_job, received_output))
            return "validated-output.png", Path("/private/checked/output.png")

        public = present_job(job, resolve_preview)

        self.assertIs(received[0][1], output)
        self.assertEqual(
            public["outputs"][0]["preview_filename"],
            "preview.png",
            "public metadata keeps only Flask's safe preview basename",
        )
        self.assertEqual(
            output["preview_filename"],
            original_preview_filename,
            "resolver input and persisted record remain unchanged",
        )
        self.assertEqual(public["preview_urls"], public["image_urls"])
        self.assertNotIn(PRIVATE_SENTINEL, json.dumps(public))

    def test_job_schema_is_strict_and_preserves_set_null_but_omits_missing_fields(self):
        value = {
            **_job(outputs=[{"output_filename": "result.png", "client_image_id": None}]),
            "preview_urls": ["/static/uploads/jobs/" + "a" * 32 + "/result.png"],
            "image_urls": ["/static/uploads/jobs/" + "a" * 32 + "/result.png"],
            "download_filenames": ["result.png"],
            "results_page_url": "/results/" + "a" * 32,
            "status_url": "/api/jobs/" + "a" * 32,
        }
        model = ProcessingJob.model_validate(value)
        dumped = model.model_dump(exclude_unset=True)
        self.assertIsNone(dumped["outputs"][0]["client_image_id"])
        self.assertNotIn("preview_filename", dumped["outputs"][0])

        with self.assertRaises(ValidationError):
            ProcessingJob.model_validate({**value, "total_items": "1"})
        with self.assertRaises(ValidationError):
            ProcessingJob.model_validate({**value, "private_path": PRIVATE_SENTINEL})
        with self.assertRaises(ValidationError):
            ProcessingJob.model_validate({**value, "download_filenames": ["../private.png"]})
        for unsafe_url in ("//external.test/path", r"/bad\path", "/bad\npath"):
            with self.subTest(unsafe_url=unsafe_url), self.assertRaises(ValidationError):
                ProcessingJob.model_validate({**value, "status_url": unsafe_url})

    def test_palette_projection_skips_malformed_weights_without_leaking(self):
        job = _job(
            type="palette",
            source="palette",
            palette=[
                {"hex": "#123456", "frequency": 0.5},
                {"hex": "#654321", "frequency": 10**1000},
                {"hex": "#abcdef", "frequency": 0},
                {"hex": "#000000", "frequency": False},
                {"hex": PRIVATE_SENTINEL, "frequency": 0.5},
            ],
            outputs=[{"output_filename": "palette.png"}],
        )

        public = present_job(
            job,
            lambda _job, _output: ("palette.png", Path("/synthetic/palette.png")),
        )

        self.assertEqual(public["palette"], [{"hex": "#123456", "frequency": 0.5}])
        self.assertNotIn(PRIVATE_SENTINEL, json.dumps(public))

    def test_validation_errors_are_safe_json_400_or_distinguished_html(self):
        router = APIRouter()

        @router.post("/validate")
        def validate(payload: _ValidationInput = Body(...)):
            return {"count": payload.count}

        @router.post("/palette")
        def legacy_palette(payload: _ValidationInput = Body(...)):
            return {"count": payload.count}

        app = _test_app()
        app.include_router(router)
        with TestClient(app) as client:
            response = client.post(
                "/validate",
                json={"count": PRIVATE_SENTINEL},
                headers={"accept": "application/json"},
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"error": "Invalid request."})
            self.assertNotIn(PRIVATE_SENTINEL, response.text)

            html_response = client.post(
                "/validate",
                json={"count": PRIVATE_SENTINEL},
                headers={"accept": "text/html"},
            )
            self.assertEqual(html_response.status_code, 400)
            self.assertTrue(html_response.headers["content-type"].startswith("application/json"))
            self.assertNotIn(PRIVATE_SENTINEL, html_response.text)

            legacy_response = client.post(
                "/palette",
                json={"count": PRIVATE_SENTINEL},
                headers={"accept": "application/json"},
            )
            self.assertEqual(legacy_response.status_code, 400)
            self.assertTrue(legacy_response.headers["content-type"].startswith("text/html"))
            self.assertNotIn(PRIVATE_SENTINEL, legacy_response.text)

    def test_http_and_domain_errors_keep_safe_status_and_retry_after(self):
        router = APIRouter()

        @router.get("/busy")
        def busy():
            raise HTTPException(
                status_code=429,
                detail=PRIVATE_SENTINEL,
                headers={
                    "Retry-After": "7",
                    "X-Internal": PRIVATE_SENTINEL,
                    "Content-Length": "999",
                },
            )

        @router.get("/busy-domain")
        def busy_domain():
            raise PreviewBusy(PRIVATE_SENTINEL)

        @router.get("/expired")
        def expired():
            raise JobArtifactsExpired(PRIVATE_SENTINEL)

        @router.get("/missing-source")
        def missing_source():
            raise PreviewSourceNotFound(PRIVATE_SENTINEL)

        @router.get("/missing-job")
        def missing_job():
            raise JobNotFound(PRIVATE_SENTINEL)

        @router.get("/method-not-allowed")
        def method_not_allowed():
            raise HTTPException(
                status_code=405,
                detail=PRIVATE_SENTINEL,
                headers={"Allow": "GET", "X-Internal": PRIVATE_SENTINEL},
            )

        @router.get("/upstream-error")
        def upstream_error():
            raise HTTPException(status_code=502, detail=PRIVATE_SENTINEL)

        @router.get("/too-large")
        def too_large():
            raise HTTPException(status_code=413, detail=PRIVATE_SENTINEL)

        app = _test_app()
        app.include_router(router)
        with TestClient(app) as client:
            busy_response = client.get("/busy")
            self.assertEqual(busy_response.status_code, 429)
            self.assertEqual(busy_response.headers["retry-after"], "7")
            self.assertNotIn(PRIVATE_SENTINEL, busy_response.headers.get("x-internal", ""))
            self.assertNotEqual(busy_response.headers.get("content-length"), "999")
            self.assertNotIn(PRIVATE_SENTINEL, busy_response.text)

            busy_domain_response = client.get("/busy-domain")
            self.assertEqual(busy_domain_response.status_code, 429)
            self.assertEqual(busy_domain_response.headers["retry-after"], "1")
            self.assertNotIn(PRIVATE_SENTINEL, busy_domain_response.text)

            expired_response = client.get("/expired")
            self.assertEqual(expired_response.status_code, 410)
            self.assertNotIn(PRIVATE_SENTINEL, expired_response.text)

            missing_response = client.get("/missing-source")
            self.assertEqual(missing_response.status_code, 404)
            self.assertEqual(missing_response.json(), {"error": "Preview source not found."})
            self.assertNotIn(PRIVATE_SENTINEL, missing_response.text)

            missing_job_response = client.get("/missing-job")
            self.assertEqual(missing_job_response.status_code, 404)
            self.assertEqual(missing_job_response.json(), {"error": "Job not found"})

            method_response = client.get("/method-not-allowed")
            self.assertEqual(method_response.status_code, 405)
            self.assertEqual(method_response.headers["allow"], "GET")
            self.assertNotIn(PRIVATE_SENTINEL, method_response.text)

            upstream_response = client.get("/upstream-error")
            self.assertEqual(upstream_response.status_code, 502)
            self.assertEqual(
                upstream_response.json(),
                {"error": "An upstream service could not complete the request."},
            )
            self.assertNotIn(PRIVATE_SENTINEL, upstream_response.text)

            too_large_response = client.get("/too-large")
            self.assertEqual(too_large_response.status_code, 413)
            self.assertNotIn(PRIVATE_SENTINEL, too_large_response.text)

    def test_response_validation_and_unexpected_failures_return_generic_safe_500(self):
        router = APIRouter()

        @router.get("/invalid-response", response_model=ProcessingJob)
        def invalid_response():
            return {"private_path": PRIVATE_SENTINEL}

        @router.get("/unexpected")
        def unexpected():
            raise RuntimeError(PRIVATE_SENTINEL)

        app = _test_app()
        app.include_router(router)
        with TestClient(app, raise_server_exceptions=False) as client:
            for path in ("/invalid-response", "/unexpected"):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 500)
                    self.assertEqual(response.json(), {"error": "Internal server error."})
                    self.assertNotIn(PRIVATE_SENTINEL, response.text)


if __name__ == "__main__":
    unittest.main()
