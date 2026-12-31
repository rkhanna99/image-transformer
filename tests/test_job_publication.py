"""Publication boundaries for saved job files."""

from __future__ import annotations

import io
import mimetypes
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

from application import create_app
from services.job_uploads import upload_root


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    image = Image.new("RGB", (9, 7), color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class JobPublicationTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory(prefix="job-publication-")
        self.root = Path(self.storage.name)
        self.project_root = self.root / "project"
        self.upload_root = self.root / "private" / "jobs"
        self.job_store_root = self.root / "records"
        self.preview_root = self.root / "previews"
        ui_assets = self.project_root / "static" / "ui" / "assets"
        for directory in (
            ui_assets,
            self.upload_root,
            self.job_store_root,
            self.preview_root,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        (self.project_root / "static" / "ui" / "index.html").write_text(
            '<!doctype html><html><body><div id="root"></div></body></html>',
            encoding="utf-8",
        )
        (ui_assets / "entry.js").write_text("export {};", encoding="utf-8")
        (self.project_root / "static" / "ui" / "favicon.png").write_bytes(_png_bytes((20, 80, 150)))

        with patch("runtime.get_coordinates_from_address", return_value=(0.0, 0.0)):
            self.app = create_app(
                {
                    "TESTING": True,
                    "PROJECT_ROOT": str(self.project_root),
                    "TOOLKIT_JOB_STORE": str(self.job_store_root),
                    "TOOLKIT_UPLOAD_ROOT": str(self.upload_root),
                    "TOOLKIT_PREVIEW_ROOT": str(self.preview_root),
                    "TOOLKIT_JOB_WORKERS": 1,
                },
                serves_requests=False,
            )
        self.runtime = self.app.extensions["image_transformer"]
        self.client = self.app.test_client()

    def tearDown(self):
        self.runtime.close()
        self.storage.cleanup()

    def seed_job(self, *, status="succeeded", outputs=None, files=None):
        job_id = uuid4().hex
        job = {
            "id": job_id,
            "type": "metadata",
            "source": "metadata",
            "status": status,
            "total_items": len(outputs or []),
            "created_at": "2026-12-29T00:00:00+00:00",
            "updated_at": "2026-12-29T00:00:00+00:00",
            "outputs": outputs or [],
            "error": None,
        }
        self.runtime.job_store.save_job(job)
        job_directory = self.upload_root / job_id
        job_directory.mkdir(parents=True, exist_ok=True)
        for name, content in (files or {}).items():
            (job_directory / name).write_bytes(content)
        return job_id, job_directory

    def test_delivers_only_successful_declared_roles_and_complete_zip(self):
        image = _png_bytes((210, 70, 40))
        job_id, _job_directory = self.seed_job(
            outputs=[
                {
                    "input_filename": "private-input.jpg",
                    "output_filename": "result.png",
                    "preview_filename": "preview.png",
                }
            ],
            files={
                "private-input.jpg": b"synthetic private source",
                "result.png": image,
                "preview.png": image,
                "undeclared.png": image,
            },
        )

        with (
            self.client.get(f"/static/uploads/jobs/{job_id}/preview.png") as preview,
            self.client.get(f"/static/uploads/jobs/{job_id}/result.png") as output,
        ):
            self.assertEqual((preview.status_code, output.status_code), (200, 200))
            for response in (preview, output):
                self.assertEqual(response.headers["Cache-Control"], "private, no-store")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertTrue(response.headers["Content-Type"].startswith("image/png"))
            self.assertEqual(output.data, image)

        for filename in ("private-input.jpg", "undeclared.png", "preview.png/", "nested/result.png"):
            with self.subTest(filename=filename):
                self.assertEqual(self.get_status(f"/download/{job_id}/{filename}"), 404)

        with self.client.get(f"/download/{job_id}/result.png") as download:
            self.assertEqual(download.status_code, 200)
            self.assertTrue(download.headers["Content-Type"].startswith("image/png"))
            self.assertIn("attachment", download.headers["Content-Disposition"])
            self.assertEqual(download.headers["Cache-Control"], "private, no-store")
            self.assertEqual(download.headers["X-Content-Type-Options"], "nosniff")

        for filename in ("private-input.jpg", "undeclared.png", "nested/result.png"):
            with self.subTest(asset=filename):
                self.assertEqual(self.get_status(f"/static/uploads/jobs/{job_id}/{filename}"), 404)

        with self.client.get(f"/download-all/{job_id}") as archive_response:
            self.assertEqual(archive_response.status_code, 200)
            self.assertTrue(archive_response.headers["Content-Type"].startswith("application/zip"))
            self.assertEqual(archive_response.headers["Cache-Control"], "private, no-store")
            self.assertEqual(archive_response.headers["X-Content-Type-Options"], "nosniff")
            self.assertIn("attachment", archive_response.headers["Content-Disposition"])
            with zipfile.ZipFile(io.BytesIO(archive_response.data)) as archive:
                self.assertEqual(archive.namelist(), ["result.png"])
                self.assertEqual(archive.read("result.png"), image)

        incomplete_id, _ = self.seed_job(
            status="running",
            outputs=[{"output_filename": "result.png"}],
            files={"result.png": image},
        )
        failed_id, _ = self.seed_job(
            status="failed",
            outputs=[{"output_filename": "result.png"}],
            files={"result.png": image},
        )
        for not_ready_id in (incomplete_id, failed_id):
            self.assertEqual(self.get_status(f"/static/uploads/jobs/{not_ready_id}/result.png"), 404)
            self.assertEqual(self.get_status(f"/download/{not_ready_id}/result.png"), 404)

    def test_legacy_preview_falls_back_to_output_but_download_requires_output_role(self):
        image = _png_bytes((30, 150, 90))
        job_id, _ = self.seed_job(
            outputs=[{"output_filename": "legacy.png"}],
            files={"legacy.png": image},
        )

        with (
            self.client.get(f"/static/uploads/jobs/{job_id}/legacy.png") as preview,
            self.client.get(f"/download/{job_id}/legacy.png") as output,
        ):
            self.assertEqual((preview.status_code, output.status_code), (200, 200))
            self.assertEqual(preview.data, image)
            self.assertEqual(output.data, image)

        preview_only_id, _ = self.seed_job(
            outputs=[
                {
                    "output_filename": "result.png",
                    "preview_filename": "only-preview.png",
                }
            ],
            files={"result.png": image, "only-preview.png": image},
        )
        self.assertEqual(self.get_status(f"/static/uploads/jobs/{preview_only_id}/only-preview.png"), 200)
        self.assertEqual(self.get_status(f"/download/{preview_only_id}/only-preview.png"), 404)

    def test_missing_declared_output_is_expired_not_partially_archived(self):
        image = _png_bytes((100, 80, 60))
        job_id, job_directory = self.seed_job(
            outputs=[
                {"output_filename": "first.png"},
                {"output_filename": "second.png"},
            ],
            files={"first.png": image},
        )

        self.assertTrue(job_directory.is_dir())
        with self.client.get(f"/download/{job_id}/second.png") as missing_member:
            self.assertEqual(missing_member.status_code, 410)
            self.assertEqual(missing_member.headers["Cache-Control"], "private, no-store")
            self.assertEqual(missing_member.headers["X-Content-Type-Options"], "nosniff")
        with self.client.get(f"/download-all/{job_id}") as incomplete_archive:
            self.assertEqual(incomplete_archive.status_code, 410)
            self.assertEqual(incomplete_archive.headers["Cache-Control"], "private, no-store")
            self.assertEqual(incomplete_archive.headers["X-Content-Type-Options"], "nosniff")

    def test_declared_symlinks_and_noncanonical_job_ids_are_not_served(self):
        image = _png_bytes((40, 90, 160))
        job_id, job_directory = self.seed_job(
            outputs=[{"output_filename": "linked.png"}],
        )
        outside_file = self.root / "private-input.bin"
        outside_file.write_bytes(image)
        (job_directory / "linked.png").symlink_to(outside_file)

        self.assertEqual(self.get_status(f"/static/uploads/jobs/{job_id}/linked.png"), 410)
        self.assertEqual(self.get_status("/static/uploads/jobs/not-a-canonical-job/result.png"), 404)
        with self.client.get("/download/not-a-canonical-job/result.png") as unknown:
            self.assertEqual(unknown.status_code, 302)
            self.assertEqual(unknown.headers["Location"], "/")
            self.assertEqual(unknown.headers["Cache-Control"], "private, no-store")
            self.assertEqual(unknown.headers["X-Content-Type-Options"], "nosniff")

    def test_private_roots_under_static_and_symlink_aliases_are_not_generic_assets(self):
        image = _png_bytes((170, 100, 20))
        nested_root = self.project_root / "static" / "legacy-uploads" / "jobs"
        nested_root.mkdir(parents=True)
        nested_id = uuid4().hex
        nested_job = nested_root / nested_id
        nested_job.mkdir()
        (nested_job / "private-input.png").write_bytes(image)
        nested_app = self.make_app(nested_root)
        nested_runtime = nested_app.extensions["image_transformer"]
        self.addCleanup(nested_runtime.close)
        nested_client = nested_app.test_client()
        self.assertEqual(
            self.response_status(
                nested_client,
                f"/static/legacy-uploads/jobs/{nested_id}/private-input.png",
            ),
            404,
        )

        ui_nested_root = self.project_root / "static" / "ui" / "legacy-jobs"
        ui_nested_root.mkdir(parents=True)
        ui_nested_id = uuid4().hex
        ui_nested_job = ui_nested_root / ui_nested_id
        ui_nested_job.mkdir()
        (ui_nested_job / "private-input.png").write_bytes(image)
        ui_nested_app = self.make_app(ui_nested_root)
        ui_nested_runtime = ui_nested_app.extensions["image_transformer"]
        self.addCleanup(ui_nested_runtime.close)
        self.assertEqual(
            self.response_status(
                ui_nested_app.test_client(),
                f"/static/ui/legacy-jobs/{ui_nested_id}/private-input.png",
            ),
            404,
        )

        outside_root = self.root / "aliased-private" / "jobs"
        outside_root.mkdir(parents=True)
        alias = self.project_root / "static" / "old-upload-alias"
        alias.symlink_to(outside_root.parent, target_is_directory=True)
        alias_id = uuid4().hex
        alias_job = outside_root / alias_id
        alias_job.mkdir()
        (alias_job / "private-input.png").write_bytes(image)
        alias_app = self.make_app(alias / "jobs")
        alias_runtime = alias_app.extensions["image_transformer"]
        self.addCleanup(alias_runtime.close)
        self.assertEqual(
            self.response_status(
                alias_app.test_client(),
                f"/static/old-upload-alias/jobs/{alias_id}/private-input.png",
            ),
            404,
        )

    def test_static_serves_the_shell_and_public_ui_only(self):
        with self.client.get("/") as shell:
            self.assertEqual(shell.status_code, 200)
            self.assertEqual(shell.headers["Cache-Control"], "no-store")
            self.assertIn(b'<div id="root"></div>', shell.data)
        with self.client.get("/static/ui/assets/entry.js") as ui_asset:
            self.assertEqual(ui_asset.status_code, 200)
            self.assertTrue(ui_asset.headers["Content-Type"].startswith("text/javascript"))

        for path in (
            "/static/uploads/jobs/arbitrary/private-input.png",
            "/static/uploads/private-input.png",
            "/static/private/private-input.png",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get_status(path), 404)

    def test_public_ui_javascript_uses_frozen_media_type_for_get_head_and_range(self):
        path = "/static/ui/assets/entry.js"
        original_guess_type = mimetypes.guess_type

        def linux_mapping(filename, *args, **kwargs):
            if str(filename).endswith(".js"):
                return "application/javascript", None
            return original_guess_type(filename, *args, **kwargs)

        job_id, _ = self.seed_job(
            outputs=[{"output_filename": "result.js"}],
            files={"result.js": b"export {};"},
        )
        with patch.object(
            mimetypes,
            "guess_type",
            side_effect=linux_mapping,
        ):
            with self.client.get(path) as full:
                self.assertEqual(full.status_code, 200)
                self.assertEqual(full.headers["Content-Type"], "text/javascript; charset=utf-8")
            with self.client.head(path) as head:
                self.assertEqual(head.status_code, 200)
                self.assertEqual(head.data, b"")
                self.assertEqual(head.headers["Content-Type"], "text/javascript; charset=utf-8")
            with self.client.options(path) as options:
                self.assertEqual(options.status_code, 200)
                self.assertEqual(options.data, b"")
                self.assertFalse(options.headers["Content-Type"].startswith("text/javascript"))
            with self.client.get(path, headers={"Range": "bytes=0-5"}) as ranged:
                self.assertEqual(ranged.status_code, 206)
                self.assertEqual(ranged.headers["Content-Type"], "text/javascript; charset=utf-8")
            with self.client.get("/static/ui/favicon.png") as image:
                self.assertEqual(image.status_code, 200)
                self.assertTrue(image.headers["Content-Type"].startswith("image/png"))
            with self.client.get("/static/ui/assets/missing.js") as missing:
                self.assertEqual(missing.status_code, 404)
                self.assertFalse(missing.headers["Content-Type"].startswith("text/javascript"))
            with self.client.get(f"/download/{job_id}/result.js") as download:
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.headers["Content-Type"], "application/javascript; charset=utf-8")

    def test_job_record_and_preview_roots_under_public_ui_are_excluded(self):
        ui_root = self.project_root / "static" / "ui"
        upload_root = ui_root / "private-uploads" / "jobs"
        record_root = ui_root / "private-records"
        preview_root = ui_root / "private-previews"
        for path in (upload_root, record_root, preview_root):
            path.mkdir(parents=True)
        (record_root / "synthetic.json").write_text("{}", encoding="utf-8")
        (preview_root / "synthetic-source.bin").write_bytes(b"synthetic private source")
        job_id = uuid4().hex
        job_directory = upload_root / job_id
        job_directory.mkdir()
        (job_directory / "private-input.png").write_bytes(_png_bytes((80, 40, 20)))

        app = self.make_app(upload_root, record_root, preview_root)
        runtime = app.extensions["image_transformer"]
        self.addCleanup(runtime.close)
        client = app.test_client()
        for path in (
            f"/static/ui/private-uploads/jobs/{job_id}/private-input.png",
            "/static/ui/private-records/synthetic.json",
            "/static/ui/private-previews/synthetic-source.bin",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.response_status(client, path), 404)

    def test_default_storage_moves_outside_static_and_explicit_roots_are_preserved(self):
        custom_project = self.root / "default-project"
        with patch.dict(os.environ):
            os.environ.pop("TOOLKIT_UPLOAD_ROOT", None)
            self.assertEqual(
                upload_root(custom_project),
                custom_project / "data" / "artifacts" / "jobs",
            )
            with patch("runtime.get_coordinates_from_address", return_value=(0.0, 0.0)):
                app = create_app(
                    {
                        "TESTING": True,
                        "PROJECT_ROOT": str(custom_project),
                        "TOOLKIT_JOB_STORE": str(self.root / "default-records"),
                        "TOOLKIT_PREVIEW_ROOT": str(self.root / "default-previews"),
                    },
                    serves_requests=False,
                )
            runtime = app.extensions["image_transformer"]
            self.addCleanup(runtime.close)
            self.assertEqual(runtime.upload_root, custom_project / "data" / "artifacts" / "jobs")
            self.assertFalse(runtime.upload_root.is_relative_to(custom_project / "static"))
            with patch("runtime.get_coordinates_from_address", return_value=(0.0, 0.0)):
                override_app = create_app(
                    {
                        "TESTING": True,
                        "PROJECT_ROOT": str(custom_project),
                        "TOOLKIT_JOB_STORE": str(self.root / "override-records"),
                        "TOOLKIT_UPLOAD_ROOT": str(self.root / "preserved-custom-root"),
                        "TOOLKIT_PREVIEW_ROOT": str(self.root / "override-previews"),
                    },
                    serves_requests=False,
                )
            override_runtime = override_app.extensions["image_transformer"]
            self.addCleanup(override_runtime.close)
            self.assertEqual(override_runtime.upload_root, self.root / "preserved-custom-root")

    @staticmethod
    def response_status(client, path: str) -> int:
        response = client.get(path)
        try:
            return response.status_code
        finally:
            response.close()

    def get_status(self, path: str) -> int:
        return self.response_status(self.client, path)

    def make_app(
        self,
        upload_root: Path,
        job_store_root: Path | None = None,
        preview_root: Path | None = None,
    ):
        suffix = uuid4().hex
        with patch("runtime.get_coordinates_from_address", return_value=(0.0, 0.0)):
            return create_app(
                {
                    "TESTING": True,
                    "PROJECT_ROOT": str(self.project_root),
                    "TOOLKIT_JOB_STORE": str(job_store_root or self.root / f"records-{suffix}"),
                    "TOOLKIT_UPLOAD_ROOT": str(upload_root),
                    "TOOLKIT_PREVIEW_ROOT": str(preview_root or self.root / f"previews-{suffix}"),
                    "TOOLKIT_JOB_WORKERS": 1,
                },
                serves_requests=False,
            )


if __name__ == "__main__":
    unittest.main()
