"""Application factory isolation and process lifecycle tests."""

import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from application import create_app
from services.job_store import JobStore


_gunicorn_config_spec = importlib.util.spec_from_file_location(
    "image_transformer_gunicorn_config",
    Path(__file__).resolve().parents[1] / "gunicorn.conf.py",
)
gunicorn_config = importlib.util.module_from_spec(_gunicorn_config_spec)
_gunicorn_config_spec.loader.exec_module(gunicorn_config)


def config_for(root: Path, *, metrics: bool = False) -> dict:
    return {
        "TESTING": True,
        "TOOLKIT_TEST_METRICS": "1" if metrics else "0",
        "TOOLKIT_JOB_STORE": str(root / "jobs"),
        "TOOLKIT_UPLOAD_ROOT": str(root / "uploads" / "jobs"),
        "TOOLKIT_PREVIEW_ROOT": str(root / "preview-sources"),
    }


class ApplicationFactoryTests(unittest.TestCase):
    def test_apps_keep_roots_services_and_optional_routes_isolated(self):
        with tempfile.TemporaryDirectory() as first_root, tempfile.TemporaryDirectory() as second_root:
            first = create_app(config_for(Path(first_root)), serves_requests=False)
            second = create_app(config_for(Path(second_root), metrics=True), serves_requests=False)
            first_runtime = first.extensions["image_transformer"]
            second_runtime = second.extensions["image_transformer"]
            try:
                self.assertIsNot(first_runtime, second_runtime)
                self.assertIsNot(first_runtime.job_store, second_runtime.job_store)
                self.assertNotEqual(first_runtime.job_store.root, second_runtime.job_store.root)
                self.assertEqual(first.test_client().get("/healthz").status_code, 200)
                self.assertEqual(second.test_client().get("/healthz").status_code, 200)
                self.assertEqual(first.test_client().get("/__test__/preview-metrics").status_code, 404)
                self.assertEqual(second.test_client().get("/__test__/preview-metrics").status_code, 200)
            finally:
                first_runtime.close()
                second_runtime.close()

    def test_serving_startup_recovers_jobs_and_close_clears_only_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = JobStore(root / "jobs")
            interrupted = store.create_job("metadata", "metadata", 1)
            artifact_folder = root / "uploads" / "jobs" / interrupted["id"]
            artifact_folder.mkdir(parents=True)
            (artifact_folder / "output.jpg").write_bytes(b"image")

            serving = create_app(config_for(root), serves_requests=True)
            runtime = serving.extensions["image_transformer"]
            try:
                recovered = runtime.job_store.load_job(interrupted["id"])
                self.assertEqual(recovered["status"], "failed")
                self.assertEqual(
                    recovered["error"],
                    "Job interrupted by application restart",
                )
            finally:
                runtime.close(clear_artifacts=True)

            self.assertTrue(store.job_path(interrupted["id"]).is_file())
            self.assertFalse(artifact_folder.exists())

    def test_gunicorn_worker_exit_closes_runtime_without_clearing_saved_artifacts(self):
        runtime = Mock()
        worker = SimpleNamespace(
            wsgi=SimpleNamespace(extensions={"image_transformer": runtime})
        )

        gunicorn_config.worker_exit(None, worker)

        runtime.close.assert_called_once_with(clear_artifacts=False, wait=False)

    def test_gunicorn_master_cleanup_skips_reexec_and_clears_on_exit(self):
        with patch.object(gunicorn_config, "clear_job_uploads") as clear_uploads:
            gunicorn_config.on_exit(SimpleNamespace(reexec_pid=123))
            clear_uploads.assert_not_called()

            gunicorn_config.on_exit(SimpleNamespace(reexec_pid=None))
            clear_uploads.assert_called_once_with(gunicorn_config.upload_root())

    def test_services_are_callable_without_flask_request_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            app = create_app(config_for(Path(temporary)), serves_requests=False)
            runtime = app.extensions["image_transformer"]
            try:
                with self.assertRaisesRegex(ValueError, r"absolute HTTP\(S\) URL"):
                    runtime.qr_generation.generate(
                        {"url": "not a URL"},
                        reference_image=None,
                        reference_source_id=None,
                        workspace_id="test-workspace",
                    )
            finally:
                runtime.close()
