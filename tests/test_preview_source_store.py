import io
import json
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import random
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

from backend.config import LifecycleMode, runtime_settings_from_environment
from backend.main import create_app as create_asgi_app

_test_storage = tempfile.TemporaryDirectory(prefix="image-toolkit-preview-source-tests-")
from application import create_app
from services import job_artifacts
from services import transient_inputs as transient_inputs_module
from services.preview_source_store import (
    PreviewSourceCapacity,
    PreviewSourceInvalid,
    PreviewSourceNotFound,
    PreviewSourceTooLarge,
    PreviewSourceStore,
)
from runtime import RuntimeSettings, create_runtime
from services.transient_inputs import TransientInputOwner, TransientInputOwnershipError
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


def runtime_settings_for(root):
    root = Path(root)
    project = root / "project"
    return RuntimeSettings(
        project_root=project,
        upload_root=root / "artifacts" / "jobs",
        job_store_root=root / "records",
        preview_source_root=project / "static" / "private-preview-scratch",
    )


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
        self.store.close()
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

    def test_registration_and_repeated_touches_do_not_write_a_manifest(self):
        source = self.register()
        for _ in range(3):
            with self.store.lease(source.source_id, "workspace-a"):
                pass

        self.assertEqual({path.name for path in source.directory.iterdir()}, {"original"})
        self.assertFalse(any(path.name.startswith("manifest") for path in self.store.root.rglob("*")))

    def test_background_sweeper_reclaims_idle_sources_without_traffic(self):
        source = self.register()
        self.store.start_expiry_sweeper(interval_seconds=0.01)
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

    def test_failed_display_temp_remains_charged_and_is_removed_on_retry(self):
        source = self.register()
        partial = b"partial display bytes"
        original_unlink = Path.unlink

        def fail_display_temp(path, *args, **kwargs):
            if path.name == "display.png.tmp":
                raise PermissionError("simulated display cleanup failure")
            return original_unlink(path, *args, **kwargs)

        def interrupted_save(_image, file_object, **_kwargs):
            file_object.write(partial)
            raise OSError("simulated display write failure")

        with patch.object(Path, "unlink", new=fail_display_temp):
            with patch.object(Image.Image, "save", new=interrupted_save):
                with self.assertRaisesRegex(OSError, "simulated display write failure"):
                    self.store.create_display_image(source)

        self.assertEqual(source.pending_display_bytes, len(partial))
        self.assertEqual(self.store._reserved_bytes, 0)
        self.assertEqual(
            self.store._source_disk_bytes(source),
            source.byte_size + len(partial),
        )
        temporary_path = source.directory / "display.png.tmp"
        self.assertEqual(temporary_path.read_bytes(), partial)

        self.store.max_total_bytes = source.byte_size + len(partial)
        with self.store.lease(source.source_id, "workspace-a"):
            with self.assertRaises(PreviewSourceCapacity):
                self.register()

        self.store.max_total_bytes = source.byte_size + 10_000
        display = self.store.create_display_image(source)
        self.assertTrue(display.is_file())
        self.assertFalse(temporary_path.exists())
        self.assertEqual(source.pending_display_bytes, 0)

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
            self.assertFalse(self.store.release(source.source_id, "workspace-a"))
            self.assertTrue(source.original_path.is_file())
            with self.assertRaises(PreviewSourceNotFound):
                with self.store.lease(source.source_id, "workspace-a"):
                    pass
        self.assertFalse(source.directory.exists())

    def test_expired_sources_are_deleted_and_not_recoverable(self):
        source = self.register()
        self.now[0] += 61
        self.assertFalse(self.store.release(source.source_id, "workspace-a"))
        with self.assertRaises(PreviewSourceNotFound):
            with self.store.lease(source.source_id, "workspace-a"):
                pass
        self.assertFalse(source.directory.exists())

    def test_expired_active_source_is_retired_without_refresh_on_last_close(self):
        source = self.register()
        expires_at = source.expires_at

        with self.store.lease(source.source_id, "workspace-a"):
            self.now[0] = expires_at + 1
            self.assertEqual(self.store.sweep_expired(), 0)
            self.assertTrue(source.release_requested)
            self.assertTrue(source.original_path.is_file())
            with self.assertRaises(PreviewSourceNotFound):
                with self.store.lease(source.source_id, "workspace-a"):
                    pass

        self.assertEqual(source.expires_at, expires_at)
        self.assertFalse(source.directory.exists())

    def test_display_finishing_after_expiry_does_not_extend_the_source(self):
        source = self.register()
        expires_at = source.expires_at
        save_started = threading.Event()
        finish_save = threading.Event()
        original_save = Image.Image.save

        def delayed_save(image, *args, **kwargs):
            save_started.set()
            if not finish_save.wait(timeout=2):
                raise TimeoutError("Display test timed out.")
            return original_save(image, *args, **kwargs)

        def create_display():
            with self.store.lease(source.source_id, "workspace-a"):
                return self.store.create_display_image(source)

        with ThreadPoolExecutor(max_workers=1) as workers:
            with patch.object(Image.Image, "save", new=delayed_save):
                future = workers.submit(create_display)
                try:
                    self.assertTrue(save_started.wait(timeout=2))
                    self.now[0] = expires_at + 1
                    self.assertEqual(self.store.sweep_expired(), 0)
                    self.assertTrue(source.release_requested)
                finally:
                    finish_save.set()
                display_path = future.result(timeout=2)

        self.assertEqual(source.expires_at, expires_at)
        self.assertFalse(display_path.exists())
        self.assertFalse(source.directory.exists())

    def test_old_source_id_is_rejected_after_store_restart_and_fresh_source_registers(self):
        source = self.register()
        self.store.close()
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
        self.addCleanup(restarted_store.close)
        with self.assertRaises(PreviewSourceNotFound):
            with restarted_store.lease(source.source_id, "workspace-a"):
                pass

        fresh = restarted_store.register(
            io.BytesIO(oriented_jpeg_bytes()), "fresh image.jpg", "workspace-a"
        )
        self.assertNotEqual(fresh.source_id, source.source_id)
        with restarted_store.lease(fresh.source_id, "workspace-a") as staged:
            self.assertTrue(staged.original_path.is_file())

    def test_capacity_preserves_active_source_leases(self):
        first = self.register()
        second = self.register()
        with self.store.lease(first.source_id, "workspace-a"), self.store.lease(second.source_id, "workspace-a"):
            with self.assertRaises(PreviewSourceCapacity):
                self.register()
            self.assertTrue(first.original_path.is_file())
            self.assertTrue(second.original_path.is_file())

    def test_failed_removal_stays_accounted_and_retries_on_sweep(self):
        source = self.register()
        callbacks = []
        self.store.add_cleanup_callback(callbacks.append)

        with patch("services.transient_inputs.shutil.rmtree", side_effect=PermissionError("busy")):
            self.assertTrue(self.store.release(source.source_id, "workspace-a"))
            self.assertIn(source.source_id, self.store._sources)
            self.assertTrue(source.directory.exists())
            self.assertGreaterEqual(self.store._source_disk_bytes(source), source.byte_size)
            self.assertEqual(callbacks, [])
            with self.assertRaises(PreviewSourceNotFound):
                with self.store.lease(source.source_id, "workspace-a"):
                    pass

        self.assertEqual(self.store.sweep_expired(), 1)
        self.assertFalse(source.directory.exists())
        self.assertNotIn(source.source_id, self.store._sources)
        self.assertEqual(callbacks, [source.source_id])

    def test_multiple_readers_hold_source_until_last_reader_closes(self):
        source = self.register()
        first_entered = threading.Event()
        second_entered = threading.Event()
        release_readers = threading.Event()

        def hold_reader(entered):
            with self.store.lease(source.source_id, "workspace-a"):
                entered.set()
                self.assertTrue(release_readers.wait(timeout=2))

        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(hold_reader, first_entered)
            second = workers.submit(hold_reader, second_entered)
            self.assertTrue(first_entered.wait(timeout=2))
            self.assertTrue(second_entered.wait(timeout=2))
            self.assertTrue(self.store.release(source.source_id, "workspace-a"))
            release_readers.set()
            first.result(timeout=2)
            second.result(timeout=2)

        self.assertFalse(source.directory.exists())

    def test_invalid_and_oversized_inputs_leave_no_source_directory(self):
        with self.assertRaises(PreviewSourceInvalid):
            self.register(payload=b"not an image")
        with self.assertRaises(PreviewSourceTooLarge):
            self.store.register(io.BytesIO(b"x" * (1024 * 1024 + 1)), "large.bin", "workspace-a")
        self.assertEqual(self.store._sources, {})
        self.assertEqual(self.store._orphaned_allocations, set())

    def test_initial_and_midstream_read_failures_leave_no_published_source(self):
        class InitialFailure:
            def read(self, _size=-1):
                raise OSError("synthetic initial read failure")

        class MidstreamFailure:
            def __init__(self):
                self.reads = 0

            def read(self, _size=-1):
                self.reads += 1
                if self.reads == 1:
                    return b"partial synthetic input"
                raise OSError("synthetic midstream read failure")

        with self.assertRaisesRegex(OSError, "initial read"):
            self.store.register(InitialFailure(), "synthetic.bin", "workspace-a")
        with self.assertRaisesRegex(OSError, "midstream read"):
            self.store.register(MidstreamFailure(), "synthetic.bin", "workspace-a")

        self.assertEqual(self.store._sources, {})
        self.assertEqual(self.store._orphaned_allocations, set())
        self.assertEqual(self.store._reserved_bytes, 0)

    def test_uncertain_directory_scan_is_charged_at_the_full_storage_limit(self):
        source = self.register()
        with patch("services.preview_source_store.safe_directory_size", return_value=None):
            self.assertEqual(self.store._source_disk_bytes(source), self.store.max_total_bytes)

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


class TransientInputOwnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary_root = tempfile.TemporaryDirectory(prefix="image-toolkit-transient-owner-")

    def tearDown(self):
        self.temporary_root.cleanup()

    def test_owner_uses_private_random_runs_and_a_single_process_guard(self):
        root = Path(self.temporary_root.name) / "preview-root"
        root.mkdir(mode=0o755)
        root.chmod(0o755)
        owner = TransientInputOwner(root)
        try:
            run_root = owner.run_root
            allocation = owner.allocate()
            self.assertRegex(run_root.name, r"^image-transformer-run-[0-9a-f]{32}$")
            self.assertRegex(allocation.name, r"^input-[0-9a-f]{32}$")
            self.assertEqual(stat.S_IMODE(run_root.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(allocation.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o755)
            with self.assertRaises(TransientInputOwnershipError):
                TransientInputOwner(root)
            self.assertTrue(owner.release(allocation))
            self.assertTrue(owner.release(allocation))
        finally:
            owner.close()

        restarted = TransientInputOwner(root)
        restarted.close()

    def test_crash_reclaims_only_exact_owned_runs_and_never_follows_symlinks(self):
        root = Path(self.temporary_root.name) / "project" / "static" / "private-preview-scratch"
        root.mkdir(parents=True, mode=0o700)
        root.chmod(0o755)
        script = (
            "import io, os, sys\n"
            "from PIL import Image\n"
            "from services.preview_source_store import PreviewSourceStore\n"
            "from services.transient_inputs import TransientInputOwner\n"
            "owner = TransientInputOwner(sys.argv[1])\n"
            "store = PreviewSourceStore(sys.argv[1], owner=owner)\n"
            "image = Image.new('RGB', (12, 9), (25, 100, 175))\n"
            "payload = io.BytesIO()\n"
            "image.save(payload, format='PNG')\n"
            "source = store.register(io.BytesIO(payload.getvalue()), 'synthetic.png', 'workspace-a')\n"
            "print(source.source_id, flush=True)\n"
            "os._exit(0)\n"
        )
        crashed_process = subprocess.run(
            [sys.executable, "-c", script, str(root)],
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        old_source_id = crashed_process.stdout.strip()
        self.assertRegex(old_source_id, r"^[0-9a-f]{32}$")
        stale_runs = [
            path for path in root.iterdir()
            if path.name.startswith("image-transformer-run-") and path.is_dir()
        ]
        self.assertEqual(len(stale_runs), 1)
        stale_run = stale_runs[0]

        unknown_run = root / "image-transformer-run-not-a-generated-name"
        unknown_run.mkdir(mode=0o700)
        (unknown_run / ".image-transformer-owned").write_bytes(b"image-transformer transient input owner v1\n")
        unknown_sentinel = root / ("image-transformer-run-" + "a" * 32)
        unknown_sentinel.mkdir(mode=0o700)
        (unknown_sentinel / ".image-transformer-owned").write_bytes(b"different owner\n")
        external = Path(self.temporary_root.name) / "external-target"
        external.mkdir()
        external_marker = external / "keep.txt"
        external_marker.write_text("preserve", encoding="utf-8")
        link = root / ("image-transformer-run-" + "b" * 32)
        link.symlink_to(external, target_is_directory=True)

        original_rmtree = transient_inputs_module.shutil.rmtree

        def fail_stale_allocation_once(path, *args, **kwargs):
            if Path(path).name.startswith("input-"):
                raise PermissionError("simulated stale input removal failure")
            return original_rmtree(path, *args, **kwargs)

        with patch.object(transient_inputs_module.shutil, "rmtree", side_effect=fail_stale_allocation_once):
            with self.assertRaises(TransientInputOwnershipError):
                TransientInputOwner(root)
        self.assertTrue((stale_run / ".image-transformer-owned").is_file())
        self.assertTrue(stale_run.exists())

        owner = TransientInputOwner(root)
        restarted_store = PreviewSourceStore(root, owner=owner)
        try:
            self.assertFalse(stale_run.exists())
            with self.assertRaises(PreviewSourceNotFound):
                with restarted_store.lease(old_source_id, "workspace-a"):
                    pass
            fresh = restarted_store.register(
                io.BytesIO(oriented_jpeg_bytes()), "fresh.jpg", "workspace-a"
            )
            self.assertNotEqual(fresh.source_id, old_source_id)
            self.assertTrue(unknown_run.is_dir())
            self.assertTrue(unknown_sentinel.is_dir())
            self.assertTrue(link.is_symlink())
            self.assertEqual(external_marker.read_text(encoding="utf-8"), "preserve")
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o755)
        finally:
            restarted_store.close()

    def test_serving_owner_validates_disjoint_roots_before_job_recovery(self):
        root = Path(self.temporary_root.name)
        settings = runtime_settings_for(root)
        settings = RuntimeSettings(
            project_root=settings.project_root,
            upload_root=settings.upload_root,
            job_store_root=settings.job_store_root,
            preview_source_root=settings.job_store_root / "preview",
        )
        with self.assertRaises(TransientInputOwnershipError):
            create_runtime(settings, serves_requests=True)
        self.assertFalse(settings.job_store_root.exists())
        self.assertFalse(settings.upload_root.exists())

    def test_flask_and_asgi_factories_reject_a_linked_preview_root_without_touching_target(self):
        root = Path(self.temporary_root.name)
        target = root / "private-target"
        target.mkdir(mode=0o700)
        target_marker = target / "keep.txt"
        target_marker.write_text("synthetic marker", encoding="utf-8")
        linked_root = root / "preview-link"
        linked_root.symlink_to(target, target_is_directory=True)

        flask_config = {
            "TESTING": True,
            "PROJECT_ROOT": str(root / "flask-project"),
            "TOOLKIT_JOB_STORE": str(root / "flask-records"),
            "TOOLKIT_UPLOAD_ROOT": str(root / "flask-artifacts" / "jobs"),
            "TOOLKIT_PREVIEW_ROOT": str(linked_root),
        }
        with self.assertRaises(TransientInputOwnershipError):
            create_app(flask_config, serves_requests=True)
        self.assertEqual(target_marker.read_text(encoding="utf-8"), "synthetic marker")
        self.assertEqual({path.name for path in target.iterdir()}, {"keep.txt"})

        asgi_settings = runtime_settings_from_environment({
            "PROJECT_ROOT": str(root / "asgi-project"),
            "TOOLKIT_JOB_STORE": str(root / "asgi-records"),
            "TOOLKIT_UPLOAD_ROOT": str(root / "asgi-artifacts" / "jobs"),
            "TOOLKIT_PREVIEW_ROOT": str(linked_root),
        })
        self.assertEqual(asgi_settings.preview_source_root, linked_root)
        asgi_app = create_asgi_app(settings=asgi_settings, mode=LifecycleMode.TEST)
        with self.assertRaises(TransientInputOwnershipError):
            with TestClient(asgi_app):
                pass
        self.assertEqual(target_marker.read_text(encoding="utf-8"), "synthetic marker")
        self.assertEqual({path.name for path in target.iterdir()}, {"keep.txt"})

    def test_nonserving_runtime_does_not_claim_or_sweep_the_serving_root(self):
        settings = runtime_settings_for(Path(self.temporary_root.name))
        test_runtime = create_runtime(settings, serves_requests=False)
        serving_runtime = None
        try:
            self.assertIsNone(test_runtime.preview_source_store._owner)
            self.assertIsNone(test_runtime.preview_source_store._sweeper_thread)
            serving_runtime = create_runtime(settings, serves_requests=True)
            self.assertIsNotNone(serving_runtime.preview_source_store._owner)
            self.assertIsNotNone(serving_runtime.preview_source_store._sweeper_thread)
        finally:
            if serving_runtime is not None:
                serving_runtime.close()
            test_runtime.close()

    def test_wait_false_defers_source_removal_and_artifact_clear_until_reader_closes(self):
        settings = runtime_settings_for(Path(self.temporary_root.name))
        runtime = create_runtime(settings, serves_requests=True)
        source = runtime.preview_source_store.register(
            io.BytesIO(oriented_jpeg_bytes()), "synthetic.jpg", "workspace-a"
        )
        artifact = runtime.upload_root / "synthetic" / "result.png"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"synthetic generated output")

        with runtime.preview_source_store.lease(source.source_id, "workspace-a"):
            runtime.close(clear_artifacts=True, wait=False)
            self.assertTrue(source.original_path.is_file())
            self.assertTrue(artifact.is_file())
            with self.assertRaises(TransientInputOwnershipError):
                create_runtime(settings, serves_requests=True)

        self.assertFalse(source.directory.exists())
        restarted = create_runtime(settings, serves_requests=True)
        restarted.close()
        self.assertTrue(artifact.is_file())

    def test_wait_false_defers_owner_release_until_active_registration_cleans_up(self):
        settings = runtime_settings_for(Path(self.temporary_root.name))
        runtime = create_runtime(settings, serves_requests=True)
        read_started = threading.Event()
        continue_read = threading.Event()
        errors = []

        class PausingStream(io.BytesIO):
            def __init__(self, payload):
                super().__init__(payload)
                self.paused = False

            def read(self, size=-1):
                if not self.paused:
                    self.paused = True
                    read_started.set()
                    if not continue_read.wait(timeout=2):
                        raise TimeoutError("Registration test timed out.")
                return super().read(size)

        def register():
            try:
                runtime.preview_source_store.register(
                    PausingStream(oriented_jpeg_bytes()), "synthetic.jpg", "workspace-a"
                )
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=register)
        worker.start()
        self.assertTrue(read_started.wait(timeout=2))
        started = time.monotonic()
        runtime.close(wait=False)
        self.assertLess(time.monotonic() - started, 1)
        with self.assertRaises(TransientInputOwnershipError):
            create_runtime(settings, serves_requests=True)

        continue_read.set()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PreviewSourceCapacity)
        self.assertEqual(runtime.preview_source_store._sources, {})
        restarted = create_runtime(settings, serves_requests=True)
        restarted.close()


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
