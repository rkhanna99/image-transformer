"""FastAPI factory imports and isolated serving lifespan regressions."""

from contextlib import asynccontextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

import backend.lifespan as lifespan_module
from backend.config import LifecycleMode, runtime_settings_from_environment
from backend.dependencies import get_job_submission, get_runtime
from backend.main import create_app
from runtime import ApplicationRuntime, RuntimeSettings, create_runtime
from services.job_submission import JobSubmissionService
from services.job_store import JobStore
from services.job_uploads import clear_job_uploads


def settings_for(root: Path) -> RuntimeSettings:
    return RuntimeSettings(
        project_root=root,
        upload_root=root / "artifacts" / "jobs",
        job_store_root=root / "records",
        preview_source_root=root / "temporary" / "sources",
        job_workers=1,
    )


def fake_geocoder(_address: str) -> tuple[float, float]:
    return 0.0, 0.0


def factory_with_recording_queue(events: list[tuple]):
    def build(settings: RuntimeSettings, *, serves_requests: bool, geocoder=None) -> ApplicationRuntime:
        runtime = create_runtime(
            settings,
            serves_requests=serves_requests,
            geocoder=geocoder or fake_geocoder,
        )
        serving_queue = runtime.job_queue

        class RecordingQueue:
            def shutdown(self, *, wait: bool = True, cancel_futures: bool = False) -> None:
                events.append(("drain", wait, cancel_futures))
                serving_queue.shutdown(wait=wait, cancel_futures=cancel_futures)

        runtime.job_queue = RecordingQueue()
        return runtime

    return build


class AsgiFactoryTests(unittest.TestCase):
    def test_import_is_side_effect_free_and_factory_has_no_public_routes_by_default(self):
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-import-") as temporary:
            root = Path(temporary)
            jobs = JobStore(root / "jobs")
            jobs.create_job("metadata", "metadata", 1)
            before = {
                path.name: path.read_bytes()
                for path in (root / "jobs").glob("*.json")
            }
            env = os.environ.copy()
            env.update(
                {
                    "TOOLKIT_JOB_STORE": str(root / "jobs"),
                    "TOOLKIT_UPLOAD_ROOT": str(root / "uploads" / "jobs"),
                    "TOOLKIT_PREVIEW_ROOT": str(root / "previews"),
                    "TOOLKIT_TEST_METRICS": "0",
                }
            )
            script = textwrap.dedent(
                """
                import os
                import threading
                from pathlib import Path

                before_records = {
                    path.name: path.read_bytes()
                    for path in Path(os.environ["TOOLKIT_JOB_STORE"]).glob("*.json")
                }
                before_threads = {thread.ident for thread in threading.enumerate()}
                import backend.main
                after_threads = {thread.ident for thread in threading.enumerate()}
                after_records = {
                    path.name: path.read_bytes()
                    for path in Path(os.environ["TOOLKIT_JOB_STORE"]).glob("*.json")
                }
                assert before_records == after_records
                assert before_threads == after_threads
                assert not Path(os.environ["TOOLKIT_UPLOAD_ROOT"]).exists()
                assert not Path(os.environ["TOOLKIT_PREVIEW_ROOT"]).exists()
                """
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(before, {path.name: path.read_bytes() for path in (root / "jobs").glob("*.json")})

        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-factory-") as temporary:
            app = create_app(settings=settings_for(Path(temporary)))
            self.assertIsNone(app.openapi_url)
            self.assertIsNone(app.docs_url)
            self.assertIsNone(app.redoc_url)
            self.assertEqual(app.routes, [])
            self.assertFalse((Path(temporary) / "records").exists())

    def test_environment_translation_and_explicit_settings_keep_paths_and_limits(self):
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-config-") as temporary:
            root = Path(temporary)
            values = {
                "TOOLKIT_JOB_STORE": str(root / "records"),
                "TOOLKIT_PREVIEW_ROOT": str(root / "temporary" / "sources"),
                "TOOLKIT_UPLOAD_ROOT": str(root / "private-artifacts" / "jobs"),
                "TOOLKIT_PREVIEW_TTL_SECONDS": "900",
                "TOOLKIT_PREVIEW_MAX_SOURCE_BYTES": "123456",
                "TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS": "7654321",
                "TOOLKIT_PREVIEW_MAX_TOTAL_BYTES": "9876543",
                "TOOLKIT_PREVIEW_MAX_SOURCES": "9",
                "TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE": "640",
                "TOOLKIT_JOB_WORKERS": "3",
                "TOOLKIT_TEST_METRICS": "1",
            }
            with patch.dict(os.environ, values):
                settings = runtime_settings_from_environment()
                app = create_app(settings=settings)

            self.assertEqual(settings.project_root, Path(__file__).resolve().parents[1])
            self.assertEqual(settings.upload_root, root / "private-artifacts" / "jobs")
            self.assertEqual(settings.job_store_root, root / "records")
            self.assertEqual(settings.preview_source_root, root / "temporary" / "sources")
            self.assertEqual(settings.preview_ttl_seconds, 900)
            self.assertEqual(settings.preview_max_source_bytes, 123456)
            self.assertEqual(settings.preview_max_source_pixels, 7654321)
            self.assertEqual(settings.preview_max_total_bytes, 9876543)
            self.assertEqual(settings.preview_max_sources, 9)
            self.assertEqual(settings.preview_display_max_edge, 640)
            self.assertEqual(settings.job_workers, 3)
            self.assertIs(app.state.runtime_settings, settings)
            self.assertTrue(app.state.test_metrics_enabled)
            self.assertFalse((root / "records").exists())

            private_project = root / "isolated-project"
            with patch.dict(
                os.environ,
                {"PROJECT_ROOT": str(private_project)},
                clear=True,
            ):
                moved_defaults = runtime_settings_from_environment()
            self.assertEqual(moved_defaults.project_root, private_project.resolve())
            self.assertEqual(
                moved_defaults.upload_root,
                private_project.resolve() / "data" / "artifacts" / "jobs",
            )

            shared_default = root / "runtime-selected-artifacts" / "jobs"
            with patch.dict(os.environ, {}, clear=True):
                with patch("backend.config.upload_root", return_value=shared_default):
                    shared_default_settings = runtime_settings_from_environment()
            self.assertEqual(shared_default_settings.upload_root, shared_default.resolve())

    def test_typed_runtime_provider_and_custom_lifespan_are_overridable(self):
        router = APIRouter()

        @router.get("/runtime")
        def runtime_marker(service: JobSubmissionService = Depends(get_job_submission)):
            return {"marker": service.marker}

        default_runtime = SimpleNamespace(job_submission=SimpleNamespace(marker="lifespan"))

        @asynccontextmanager
        async def custom_lifespan(app):
            app.state.runtime = default_runtime
            try:
                yield
            finally:
                app.state.runtime = None

        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-provider-") as temporary:
            app = create_app(
                settings=settings_for(Path(temporary)),
                lifespan=custom_lifespan,
                routers=[router],
            )
            with TestClient(app) as client:
                self.assertEqual(client.get("/runtime").json(), {"marker": "lifespan"})
                override = SimpleNamespace(job_submission=SimpleNamespace(marker="override"))
                app.dependency_overrides[get_runtime] = lambda: override
                self.assertEqual(client.get("/runtime").json(), {"marker": "override"})
                app.dependency_overrides.clear()
            self.assertIsNone(getattr(app.state, "runtime", None))

    def test_reload_supervisor_does_not_construct_runtime_or_storage(self):
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-supervisor-") as temporary:
            root = Path(temporary)
            app = create_app(
                settings=settings_for(root),
                mode=LifecycleMode.RELOAD_SUPERVISOR,
            )
            with patch.object(lifespan_module, "create_runtime") as build_runtime:
                with TestClient(app):
                    build_runtime.assert_not_called()
                    self.assertIsNone(getattr(app.state, "runtime", None))
            self.assertFalse((root / "records").exists())
            self.assertFalse((root / "artifacts").exists())
            self.assertFalse((root / "temporary").exists())

    def test_default_and_serving_reload_modes_preserve_artifacts(self):
        environments = (
            ({"DEV": "0", "FLASK_ENV": "", "TOOLKIT_RELOAD": "0"}, "default"),
            ({"DEV": "0", "FLASK_ENV": "", "TOOLKIT_RELOAD": "1"}, "toolkit-reload"),
            ({"DEV": "development", "FLASK_ENV": "", "TOOLKIT_RELOAD": "0"}, "dev-development"),
        )
        for environment, label in environments:
            with self.subTest(mode=label), tempfile.TemporaryDirectory(
                prefix="image-transformer-asgi-preserve-"
            ) as temporary:
                root = Path(temporary)
                artifact_root = root / "artifacts" / "jobs"
                owned = artifact_root / ("c" * 32)
                owned.mkdir(parents=True)
                artifact = owned / "output.jpg"
                artifact.write_bytes(b"synthetic-output")
                env = {
                    **environment,
                    "TESTING": "0",
                    "TOOLKIT_ASGI_MODE": "",
                }
                with patch.dict(os.environ, env):
                    app = create_app(settings=settings_for(root), geocoder=fake_geocoder)
                self.assertEqual(app.state.lifecycle_mode, LifecycleMode.DEVELOPMENT)
                with TestClient(app):
                    self.assertIsNotNone(app.state.runtime)
                    self.assertTrue(app.state.runtime.preview_source_store._sweeper_thread.is_alive())
                self.assertTrue(artifact.is_file())
                self.assertEqual(artifact.read_bytes(), b"synthetic-output")

    def test_router_startup_failure_drains_runtime_without_final_artifact_cleanup(self):
        @asynccontextmanager
        async def failed_router_lifespan(_app):
            raise RuntimeError("router startup failed")
            yield

        router = APIRouter(lifespan=failed_router_lifespan)
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-router-failure-") as temporary:
            root = Path(temporary)
            artifact_root = root / "artifacts" / "jobs"
            owned = artifact_root / ("d" * 32)
            owned.mkdir(parents=True)
            artifact = owned / "output.jpg"
            artifact.write_bytes(b"synthetic-output")
            sentinel = artifact_root / "keep.txt"
            sentinel.write_text("sentinel", encoding="utf-8")
            app = create_app(
                settings=settings_for(root),
                mode=LifecycleMode.PRODUCTION,
                routers=[router],
                geocoder=fake_geocoder,
            )
            events: list[tuple] = []
            built: list[ApplicationRuntime] = []
            base_build = factory_with_recording_queue(events)

            def build(*args, **kwargs):
                runtime = base_build(*args, **kwargs)
                built.append(runtime)
                return runtime

            with patch.object(lifespan_module, "create_runtime", side_effect=build):
                with patch("runtime.clear_job_uploads") as clear_uploads:
                    with self.assertRaisesRegex(RuntimeError, "router startup failed"):
                        with TestClient(app):
                            self.fail("router startup failure must abort client entry")
                    clear_uploads.assert_not_called()

            self.assertEqual(events, [("drain", True, False)])
            self.assertEqual(len(built), 1)
            sweeper = built[0].preview_source_store
            self.assertIsNone(sweeper._sweeper_thread)
            self.assertEqual(artifact.read_bytes(), b"synthetic-output")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "sentinel")

    def test_failed_startup_preserves_artifacts(self):
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-failed-startup-") as temporary:
            root = Path(temporary)
            artifact_root = root / "artifacts" / "jobs"
            owned = artifact_root / ("a" * 32)
            owned.mkdir(parents=True)
            artifact = owned / "output.jpg"
            artifact.write_bytes(b"synthetic-output")
            unrelated = artifact_root / "keep.txt"
            unrelated.write_text("sentinel", encoding="utf-8")
            app = create_app(settings=settings_for(root), mode=LifecycleMode.PRODUCTION)

            with patch.object(lifespan_module, "create_runtime", side_effect=RuntimeError("startup failed")) as build:
                with self.assertRaisesRegex(RuntimeError, "startup failed"):
                    with TestClient(app):
                        self.fail("failed runtime construction must not enter the application")
                build.assert_called_once()

            self.assertEqual(artifact.read_bytes(), b"synthetic-output")
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "sentinel")

    def test_two_applications_are_isolated_and_repeated_test_lifespans_stop_sweepers(self):
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-first-") as first_dir, tempfile.TemporaryDirectory(
            prefix="image-transformer-asgi-second-"
        ) as second_dir:
            first_root = Path(first_dir)
            second_root = Path(second_dir)
            interrupted = JobStore(first_root / "records").create_job("metadata", "metadata", 1)
            owned = first_root / "artifacts" / "jobs" / ("b" * 32)
            owned.mkdir(parents=True)
            artifact = owned / "output.jpg"
            artifact.write_bytes(b"synthetic-output")
            sentinel = first_root / "artifacts" / "jobs" / "keep.txt"
            sentinel.write_text("sentinel", encoding="utf-8")

            first = create_app(
                settings=settings_for(first_root),
                mode=LifecycleMode.TEST,
                geocoder=fake_geocoder,
            )
            second = create_app(
                settings=settings_for(second_root),
                mode=LifecycleMode.TEST,
                geocoder=fake_geocoder,
            )
            first_runs = []
            events: list[tuple] = []
            build = factory_with_recording_queue(events)
            with patch.object(lifespan_module, "create_runtime", side_effect=build):
                for _ in range(2):
                    with TestClient(first) as first_client, TestClient(second) as second_client:
                        self.assertEqual(first_client.get("/missing").status_code, 404)
                        self.assertEqual(second_client.get("/missing").status_code, 404)
                        first_runtime = first.state.runtime
                        second_runtime = second.state.runtime
                        self.assertIsNot(first_runtime, second_runtime)
                        self.assertEqual(first_runtime.settings.job_store_root, first_root / "records")
                        self.assertEqual(second_runtime.settings.job_store_root, second_root / "records")
                        self.assertIsNot(first_runtime.job_store, second_runtime.job_store)
                        self.assertIsNot(first_runtime.job_queue, second_runtime.job_queue)
                        self.assertIsNotNone(first_runtime.preview_source_store._sweeper_thread)
                        self.assertTrue(first_runtime.preview_source_store._sweeper_thread.is_alive())
                        first_runs.append((first_runtime, first_runtime.preview_source_store._sweeper_thread))
                        recovered = first_runtime.job_store.load_job(interrupted["id"])
                        self.assertEqual(recovered["status"], "failed")
                        self.assertEqual(recovered["error"], "Job interrupted by application restart")

                    runtime, sweeper = first_runs[-1]
                    self.assertFalse(sweeper.is_alive())
                    self.assertIsNone(runtime.preview_source_store._sweeper_thread)
                    self.assertIsNone(getattr(first.state, "runtime", None))
                    self.assertIsNone(getattr(second.state, "runtime", None))

            self.assertIsNot(first_runs[0][0], first_runs[1][0])
            self.assertEqual(artifact.read_bytes(), b"synthetic-output")
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "sentinel")
            self.assertEqual([event[0] for event in events], ["drain", "drain", "drain", "drain"])
            self.assertTrue(all(event[1:] == (True, False) for event in events))

    def test_final_production_shutdown_drains_before_removing_only_owned_artifacts(self):
        with tempfile.TemporaryDirectory(prefix="image-transformer-asgi-production-") as temporary:
            root = Path(temporary)
            record = JobStore(root / "records").create_job("metadata", "metadata", 1)
            artifact_root = root / "artifacts" / "jobs"
            owned = artifact_root / record["id"]
            owned.mkdir(parents=True)
            artifact = owned / "output.jpg"
            artifact.write_bytes(b"synthetic-output")
            sentinel = artifact_root / "keep.txt"
            sentinel.write_text("sentinel", encoding="utf-8")
            app = create_app(
                settings=settings_for(root),
                mode=LifecycleMode.PRODUCTION,
                geocoder=fake_geocoder,
            )
            events: list[tuple] = []
            build = factory_with_recording_queue(events)

            def clear_after_drain(upload_root: Path) -> None:
                self.assertEqual(events[-1], ("drain", True, False))
                clear_job_uploads(upload_root)
                events.append(("cleared",))

            with patch.object(lifespan_module, "create_runtime", side_effect=build):
                with patch("runtime.clear_job_uploads", side_effect=clear_after_drain) as clear:
                    with TestClient(app) as client:
                        self.assertEqual(client.get("/missing").status_code, 404)
                        self.assertEqual(app.state.runtime.settings, settings_for(root))
                    clear.assert_called_once_with(artifact_root)

            self.assertFalse(artifact.exists())
            self.assertTrue(sentinel.is_file())
            self.assertTrue((root / "records" / f"{record['id']}.json").is_file())
            self.assertEqual(events, [("drain", True, False), ("cleared",)])


if __name__ == "__main__":
    unittest.main()
