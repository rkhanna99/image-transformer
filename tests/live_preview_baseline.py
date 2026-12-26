"""Repeatable, disposable baseline for the live-preview source and render path.

By default the runner creates deterministic synthetic fixtures for target
dimensions, orientation, alpha, panorama, and sparse-EXIF cases. `--image` also
accepts a real camera photo for a local run; it copies that input into the
temporary fixture directory and removes the copy, job, preview, and outputs
when the runner exits.

Run with the project's image-processing interpreter:
    python tests/live_preview_baseline.py --report /tmp/live-preview-baseline.json
    python tests/live_preview_baseline.py --image /path/to/camera-photo.jpg --report /tmp/live-preview-camera.json

Compare export without and during active Metadata preview churn:
    python tests/live_preview_baseline.py --fixture large_camera_like --repeat 3 --report /tmp/no-churn.json
    python tests/live_preview_baseline.py --fixture large_camera_like --repeat 3 --preview-churn-requests 10 --report /tmp/with-churn.json
"""

from __future__ import annotations

import argparse
import base64
from contextlib import redirect_stdout
from datetime import datetime, timezone
import gc
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageOps, __version__ as pillow_version
import piexif


FIXTURES = (
    {"name": "large_camera_like", "size": (7952, 5000), "format": "JPEG", "orientation": 1, "exif": "camera"},
    {"name": "rotated_portrait", "size": (1800, 1200), "format": "JPEG", "orientation": 6, "exif": "camera"},
    {"name": "transparent_png", "size": (1200, 800), "format": "PNG", "orientation": 1, "exif": "sparse"},
    {"name": "panorama", "size": (6000, 1200), "format": "JPEG", "orientation": 1, "exif": "camera"},
    {"name": "sparse_exif", "size": (1600, 1200), "format": "JPEG", "orientation": 1, "exif": "sparse"},
)


def _exif_bytes(kind: str, orientation: int) -> bytes:
    if kind == "sparse":
        return b""
    values = {
        "0th": {
            piexif.ImageIFD.Make: b"FUJIFILM",
            piexif.ImageIFD.Model: b"X-T5",
            piexif.ImageIFD.Orientation: orientation,
            piexif.ImageIFD.Software: b"Live Preview Baseline Fixture",
        },
        "Exif": {
            piexif.ExifIFD.LensModel: b"XF 16-55mm f/2.8 R LM WR",
            piexif.ExifIFD.FocalLength: (35, 1),
            piexif.ExifIFD.FNumber: (8, 1),
            piexif.ExifIFD.ExposureTime: (1, 320),
            piexif.ExifIFD.ISOSpeedRatings: 160,
            piexif.ExifIFD.DateTimeOriginal: b"2025:09:18 10:30:00",
        },
        "GPS": {},
        "1st": {},
        "thumbnail": None,
    }
    return piexif.dump(values)


def _fixture_pixels(size: tuple[int, int], seed: int) -> Image.Image:
    """Build a deterministic textured raster at a small working size, then scale it."""
    texture_size = (min(512, size[0]), min(512, size[1]))
    texture = Image.frombytes(
        "RGB",
        texture_size,
        random.Random(seed).randbytes(texture_size[0] * texture_size[1] * 3),
    )
    image = texture.resize(size, Image.Resampling.BICUBIC)
    texture.close()
    return image


def create_fixture(path: Path, spec: dict[str, Any], index: int) -> None:
    image = _fixture_pixels(spec["size"], 9001 + index)
    exif = _exif_bytes(spec["exif"], spec["orientation"])
    if spec["format"] == "PNG":
        rgba = image.convert("RGBA")
        alpha = Image.new("L", spec["size"], 255)
        draw = ImageDraw.Draw(alpha)
        draw.rectangle((0, 0, spec["size"][0] // 5, spec["size"][1]), fill=0)
        draw.rectangle((spec["size"][0] // 2, 0, spec["size"][0] // 2 + 19, spec["size"][1]), fill=128)
        rgba.putalpha(alpha)
        rgba.save(path, format="PNG", optimize=False)
        rgba.close()
        alpha.close()
    else:
        image.save(path, format="JPEG", quality=88, optimize=False, exif=exif)
    image.close()


def _file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _directory_bytes(path: Path) -> int:
    return sum(entry.stat().st_size for entry in path.rglob("*") if entry.is_file())


def _peak_rss_bytes() -> int | None:
    if not hasattr(resource, "getrusage"):
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes; Linux and the supported CI images report KiB.
    return int(value if sys.platform == "darwin" else value * 1024)


def _measure_worker(fixture_path: Path, spec: dict[str, Any], case_root: Path, report_path: Path) -> None:
    os.environ["DEV"] = "1"
    os.environ["TOOLKIT_JOB_STORE"] = str(case_root / "jobs")
    os.environ["TOOLKIT_UPLOAD_ROOT"] = str(case_root / "uploads" / "jobs")
    os.environ["TOOLKIT_PREVIEW_ROOT"] = str(case_root / "preview-sources")
    os.environ["TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS"] = "100000000"
    os.environ["LOKY_MAX_CPU_COUNT"] = "4"
    preview_churn_requests = int(os.getenv("TOOLKIT_BASELINE_PREVIEW_CHURN_REQUESTS", "0"))
    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from unittest.mock import patch

    import app as toolkit_app
    import services.image_upload_service as upload_service
    from services.qr_code_service import MAX_REFERENCE_BYTES, MAX_REFERENCE_PIXELS

    with Image.open(fixture_path) as source:
        raw_width, raw_height = source.size
        exif = source.getexif()
        orientation = exif.get(274, 1)
        exif_size = len(source.info.get("exif", b""))
        exif_ifd = exif.get_ifd(34665)
        gps_ifd = exif.get_ifd(34853)
        exif_summary = {
            "make": exif.get(271),
            "model": exif.get(272),
            "maker_note_bytes": len(exif_ifd.get(37500, b"")),
            "capture_time_present": bool(exif_ifd.get(36867) or exif_ifd.get(36868)),
            "gps_present": bool(gps_ifd),
        }
    oriented_size = (raw_height, raw_width) if orientation in {5, 6, 7, 8} else (raw_width, raw_height)
    full_size_load_calls = 0
    full_size_load_lock = threading.Lock()
    original_load = Image.Image.load
    tracked_sizes = {tuple(oriented_size), (raw_width, raw_height)}

    def count_full_size_load(image, *args, **kwargs):
        nonlocal full_size_load_calls
        filename = getattr(image, "filename", "")
        is_source_file = False
        if filename:
            filename_path = Path(filename)
            is_source_file = (
                filename_path.name == "original"
                or filename_path.name.startswith("input_")
            )
        if is_source_file and tuple(getattr(image, "size", ())) in tracked_sizes:
            with full_size_load_lock:
                full_size_load_calls += 1
        return original_load(image, *args, **kwargs)

    case_root.mkdir(parents=True, exist_ok=True)
    output_root = case_root / "outputs"
    output_root.mkdir()
    timings: dict[str, float] = {}
    counters: dict[str, int] = {}
    disk_peak = 0
    event_output = io.StringIO()

    def measure(name: str, operation):
        start = time.perf_counter()
        result = operation()
        timings[name] = (time.perf_counter() - start) * 1000
        return result

    def update_disk_peak():
        nonlocal disk_peak
        disk_peak = max(disk_peak, _directory_bytes(case_root))

    with patch.object(Image.Image, "load", new=count_full_size_load), \
         patch.object(
             toolkit_app.runtime.preview_service,
             "renderer",
             wraps=toolkit_app.runtime.preview_service.renderer,
         ) as preview_render, \
         patch.object(upload_service, "process_prepared_image", wraps=upload_service.process_prepared_image) as export_render, \
         patch.object(
             toolkit_app.runtime.job_store,
             "create_job",
             wraps=toolkit_app.runtime.job_store.create_job,
         ) as create_job, \
         redirect_stdout(event_output):
        client = toolkit_app.app.test_client()

        def register_source():
            with fixture_path.open("rb") as stream:
                return client.post(
                    "/api/preview-sources",
                    data={"image": (stream, fixture_path.name)},
                    content_type="multipart/form-data",
                )

        registration = measure("source_register_ms", register_source)
        if registration.status_code != 201:
            raise RuntimeError(f"source registration failed: {registration.status_code} {registration.get_data(as_text=True)}")
        source_data = registration.get_json()
        update_disk_peak()

        display_response = measure("display_derivative_ms", lambda: client.get(source_data["display_url"]))
        if display_response.status_code != 200:
            raise RuntimeError(f"display request failed: {display_response.status_code}")
        with Image.open(io.BytesIO(display_response.data)) as display:
            display_size = display.size
        update_disk_peak()

        settings = {
            "photoName": fixture_path.stem,
            "address": "Oeschinensee, Switzerland",
            "latitude": "46.4975",
            "longitude": "7.7149",
            "aspectRatio": "Default",
            "overlayStyle": "card",
            "themeTone": "linen-light",
            "showGpsCoordinates": True,
            "showColorStrip": True,
            "clientImageId": f"baseline-{spec['name']}",
            "customAspectRatio": None,
        }
        preview_response = measure(
            "metadata_preview_cold_ms",
            lambda: client.post(
                "/api/previews/metadata",
                json={"source_id": source_data["source_id"], "revision": "baseline-1", "settings": settings},
            ),
        )
        if preview_response.status_code != 200:
            raise RuntimeError(f"metadata preview failed: {preview_response.status_code} {preview_response.get_data(as_text=True)}")
        preview_bytes = preview_response.data
        preview_path = output_root / "metadata-preview.jpg"
        preview_path.write_bytes(preview_bytes)
        with Image.open(io.BytesIO(preview_bytes)) as preview:
            preview_size = preview.size
        update_disk_peak()

        palette32_response = measure(
            "palette_32_cold_ms",
            lambda: client.post("/api/previews/palette", json={"source_id": source_data["source_id"], "count": 32}),
        )
        if palette32_response.status_code != 200:
            raise RuntimeError(f"32-color palette preview failed: {palette32_response.status_code} {palette32_response.get_data(as_text=True)}")
        palette32 = palette32_response.get_json()["palette"]
        palette7_response = measure(
            "palette_7_cold_ms",
            lambda: client.post("/api/previews/palette", json={"source_id": source_data["source_id"], "count": 7}),
        )
        if palette7_response.status_code != 200:
            raise RuntimeError(f"seven-color palette preview failed: {palette7_response.status_code} {palette7_response.get_data(as_text=True)}")
        palette7 = palette7_response.get_json()["palette"]
        fits_before_qr = toolkit_app.runtime.preview_analysis_cache.metrics["palette_fits"]
        update_disk_peak()

        qr_response = measure(
            "qr_reference_cached_ms",
            lambda: client.post("/api/qr-code", data={
                "url": f"https://example.com/baseline/{spec['name']}",
                "format": "png",
                "transparent_background": "false",
                "reference_source_id": source_data["source_id"],
            }),
        )
        if source_data["byte_size"] > MAX_REFERENCE_BYTES:
            qr_expected_status = 413
        elif source_data["width"] * source_data["height"] > MAX_REFERENCE_PIXELS:
            qr_expected_status = 400
        else:
            qr_expected_status = 200
        if qr_response.status_code != qr_expected_status:
            raise RuntimeError(f"staged-reference QR returned {qr_response.status_code}, expected {qr_expected_status}: {qr_response.get_data(as_text=True)}")
        qr_data = qr_response.get_json() if qr_response.status_code == 200 else None
        fits_after_qr = toolkit_app.runtime.preview_analysis_cache.metrics["palette_fits"]
        qr_png = base64.b64decode(qr_data["image_data_url"].split(",", 1)[1]) if qr_data else b""
        if qr_png:
            (output_root / "qr-reference.png").write_bytes(qr_png)
        update_disk_peak()

        process_payload = {
            "sourceId": source_data["source_id"],
            "clientImageId": f"baseline-{spec['name']}",
            "address": settings["address"],
            "latitude": settings["latitude"],
            "longitude": settings["longitude"],
            "photoName": settings["photoName"],
            "aspectRatio": "Default",
            "overlayStyle": "card",
            "themeTone": "linen-light",
            "showGpsCoordinates": True,
            "showColorStrip": True,
        }
        job_response = measure(
            "metadata_generate_admission_ms",
            lambda: client.post(
                "/process-image",
                data={"payload": json.dumps(process_payload)},
                content_type="multipart/form-data",
            ),
        )
        if job_response.status_code != 202:
            raise RuntimeError(f"metadata Generate failed: {job_response.status_code} {job_response.get_data(as_text=True)}")
        job_id = job_response.get_json()["id"]

        preview_churn: dict[str, Any] | None = None
        churn_thread: threading.Thread | None = None
        if preview_churn_requests:
            session_cookie = client.get_cookie(toolkit_app.app.config.get("SESSION_COOKIE_NAME", "session"))
            if session_cookie is None:
                raise RuntimeError("The source registration did not establish a browser session for preview churn.")
            churn_client = toolkit_app.app.test_client()
            churn_client.set_cookie(
                toolkit_app.app.config.get("SESSION_COOKIE_NAME", "session"),
                session_cookie.value,
            )
            churn_started = threading.Event()
            churn_finished = threading.Event()
            churn_result: dict[str, Any] = {
                "requested": preview_churn_requests,
                "completed": 0,
                "errors": [],
            }

            def issue_preview_churn():
                churn_result["started_at"] = time.perf_counter()
                churn_started.set()
                try:
                    for index in range(preview_churn_requests):
                        preview_settings = {
                            **settings,
                            "photoName": f"preview-churn-{index}",
                            "overlayStyle": ("card", "overlay", "film")[index % 3],
                        }
                        response = churn_client.post(
                            "/api/previews/metadata",
                            json={
                                "source_id": source_data["source_id"],
                                "revision": f"preview-churn-{index}",
                                "settings": preview_settings,
                            },
                        )
                        if response.status_code == 200:
                            churn_result["completed"] += 1
                        else:
                            churn_result["errors"].append({
                                "status": response.status_code,
                                "body": response.get_data(as_text=True),
                            })
                        response.close()
                except Exception as exc:  # surfaced in the parent after joining
                    churn_result["errors"].append(str(exc))
                finally:
                    churn_result["finished_at"] = time.perf_counter()
                    churn_finished.set()

            churn_thread = threading.Thread(target=issue_preview_churn, name="metadata-preview-churn")
            churn_thread.start()
            if not churn_started.wait(timeout=10):
                raise RuntimeError("Metadata preview churn did not start.")

        job_start = time.perf_counter()
        deadline = job_start + 300
        job = None
        while time.perf_counter() < deadline:
            status_response = client.get(f"/api/jobs/{job_id}")
            job = status_response.get_json()
            if job["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.05)
        timings["metadata_generate_complete_ms"] = (time.perf_counter() - job_start) * 1000
        if not job or job["status"] != "succeeded":
            raise RuntimeError(f"metadata Generate did not succeed: {job}")
        job_finished = time.perf_counter()
        if churn_thread:
            churn_thread.join(timeout=300)
            if churn_thread.is_alive() or not churn_finished.is_set():
                raise RuntimeError("Metadata preview churn did not finish.")
            if churn_result["errors"] or churn_result["completed"] != preview_churn_requests:
                raise RuntimeError(f"Metadata preview churn failed: {churn_result}")
            churn_started_at = float(churn_result.pop("started_at"))
            churn_finished_at = float(churn_result.pop("finished_at"))
            churn_result["duration_ms"] = (churn_finished_at - churn_started_at) * 1000
            churn_result["overlap_with_generate_ms"] = max(
                0.0,
                (min(churn_finished_at, job_finished) - max(churn_started_at, job_start)) * 1000,
            )
            preview_churn = churn_result
        fits_after_generate = toolkit_app.runtime.preview_analysis_cache.metrics["palette_fits"]
        output_info = job["outputs"][0]
        output_path = (
            toolkit_app.runtime.upload_root
            / job_id
            / output_info["output_filename"]
        )
        output_bytes = output_path.read_bytes()
        with Image.open(output_path) as final_image:
            final_size = final_image.size
        update_disk_peak()

        release_response = client.delete(f"/api/preview-sources/{source_data['source_id']}")
        download_response = client.get(f"/download/{job_id}/{output_info['output_filename']}")
        if release_response.status_code != 204 or download_response.status_code != 200:
            raise RuntimeError("The job-owned download did not survive preview-source release.")
        download_data = download_response.data

        counters = {
            **toolkit_app.runtime.preview_source_store.metrics,
            **toolkit_app.runtime.preview_analysis_cache.metrics,
            "full_resolution_source_load_calls": full_size_load_calls,
            "metadata_preview_render_calls": preview_render.call_count,
            "metadata_export_render_calls": export_render.call_count,
            "jobs_created": create_job.call_count,
            "qr_added_palette_fits": fits_after_qr - fits_before_qr,
            "generate_added_palette_fits": fits_after_generate - fits_after_qr,
        }
        report = {
            "fixture": {
                "name": spec["name"],
                "synthetic": bool(spec.get("synthetic", True)),
                "format": spec["format"],
                "input_width": raw_width,
                "input_height": raw_height,
                "exif_orientation": orientation,
                "exif_summary": exif_summary,
                "oriented_width": source_data["width"],
                "oriented_height": source_data["height"],
                "input_bytes": source_data["byte_size"],
                "exif_bytes": exif_size,
            },
            "outputs": {
                "display_dimensions": display_size,
                "metadata_preview_dimensions": preview_size,
                "metadata_preview_bytes": len(preview_bytes),
                "metadata_preview_sha256": _file_hash(preview_bytes),
                "metadata_export_dimensions": final_size,
                "metadata_export_bytes": len(output_bytes),
                "metadata_export_sha256": _file_hash(output_bytes),
                "metadata_download_bytes": len(download_data),
                "palette_32_count": len(palette32),
                "palette_7_count": len(palette7),
                "qr_status": qr_response.status_code,
                "qr_dimensions": [qr_data["width"], qr_data["height"]] if qr_data else None,
                "qr_bytes": len(qr_png),
                "qr_color_source": qr_data["color_source"] if qr_data else None,
            },
            "timings_ms": timings,
            "counters": counters,
            "preview_churn": preview_churn,
            "peak_rss_bytes": _peak_rss_bytes(),
            "peak_storage_bytes": disk_peak,
            "release_status": release_response.status_code,
            "job_download_status": download_response.status_code,
        }
        report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
        download_response.close()
        display_response.close()
        preview_response.close()
        palette32_response.close()
        palette7_response.close()
        qr_response.close()
        job_response.close()


def _run_worker(
    script: Path,
    fixture_path: Path,
    spec: dict[str, Any],
    case_root: Path,
    preview_churn_requests: int = 0,
) -> dict[str, Any]:
    report_path = case_root / "worker-report.json"
    worker_environment = os.environ.copy()
    worker_environment["TOOLKIT_BASELINE_PREVIEW_CHURN_REQUESTS"] = str(preview_churn_requests)
    completed = subprocess.run(
        [
            sys.executable,
            str(script),
            "--worker",
            str(fixture_path),
            "--worker-spec",
            json.dumps(spec),
            "--case-root",
            str(case_root),
            "--worker-report",
            str(report_path),
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=worker_environment,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"Baseline worker failed for {spec['name']} (exit {completed.returncode}).\n"
            f"stdout tail:\n{completed.stdout[-3000:]}\nstderr tail:\n{completed.stderr[-5000:]}"
        )
    return json.loads(report_path.read_text(encoding="utf-8"))


def _host_report() -> dict[str, Any]:
    try:
        import numpy
        numpy_version = numpy.__version__
    except Exception:
        numpy_version = None
    try:
        import sklearn
        sklearn_version = sklearn.__version__
    except Exception:
        sklearn_version = None
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "pillow": pillow_version,
        "numpy": numpy_version,
        "scikit_learn": sklearn_version,
        "pid": os.getpid(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Write the combined JSON report to this path.")
    fixture_selection = parser.add_mutually_exclusive_group()
    fixture_selection.add_argument("--fixture", choices=[item["name"] for item in FIXTURES], help="Run one synthetic fixture instead of all five.")
    fixture_selection.add_argument("--image", type=Path, help="Run the baseline against a real local image, copied only into temporary storage.")
    parser.add_argument("--repeat", type=int, default=1, help="Run each selected fixture this many times.")
    parser.add_argument("--preview-churn-requests", type=int, default=0, help="Issue this many concurrent Metadata previews during Generate.")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-spec", help=argparse.SUPPRESS)
    parser.add_argument("--case-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-report", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    if args.preview_churn_requests < 0:
        parser.error("--preview-churn-requests cannot be negative")

    if args.worker:
        if not args.case_root or not args.worker_report:
            parser.error("worker mode requires --case-root and --worker-report")
        if args.worker_spec:
            try:
                spec = json.loads(args.worker_spec)
            except json.JSONDecodeError as exc:
                parser.error(f"Invalid worker fixture specification: {exc}")
        else:
            spec_name = args.worker.stem
            spec = next((item for item in FIXTURES if item["name"] == spec_name), None)
            if spec is None:
                parser.error(f"Unknown worker fixture: {spec_name}")
        _measure_worker(args.worker, spec, args.case_root, args.worker_report)
        return 0

    external_image: Path | None = None
    if args.image:
        external_image = args.image.expanduser().resolve()
        if not external_image.is_file():
            parser.error(f"Image file not found: {external_image}")
        try:
            with Image.open(external_image) as image:
                image_format = image.format or "UNKNOWN"
                if image_format not in Image.OPEN:
                    parser.error(f"Unsupported image format: {image_format}")
                extension = {
                    "JPEG": ".jpg",
                    "PNG": ".png",
                    "WEBP": ".webp",
                    "TIFF": ".tif",
                }.get(image_format, external_image.suffix or ".img")
        except (OSError, ValueError) as exc:
            parser.error(f"Unable to open image file: {exc}")
        selected_fixtures = [{
            "name": "camera_sample",
            "format": image_format,
            "synthetic": False,
            "extension": extension,
        }]
    else:
        selected_fixtures = [item for item in FIXTURES if not args.fixture or item["name"] == args.fixture]

    with tempfile.TemporaryDirectory(prefix="image-toolkit-live-preview-baseline-") as directory:
        temporary_root = Path(directory)
        fixture_root = temporary_root / "fixtures"
        fixture_root.mkdir()
        results = []
        for index, spec in enumerate(selected_fixtures):
            extension = spec.get("extension", ".png" if spec["format"] == "PNG" else ".jpg")
            fixture_path = fixture_root / f"{spec['name']}{extension}"
            if spec.get("synthetic", True):
                create_fixture(fixture_path, spec, index)
            else:
                assert external_image is not None
                shutil.copyfile(external_image, fixture_path)
            for repetition in range(args.repeat):
                case_name = spec["name"] if args.repeat == 1 else f"{spec['name']}-repeat-{repetition + 1}"
                case_root = temporary_root / "cases" / case_name
                result = _run_worker(
                    Path(__file__).resolve(),
                    fixture_path,
                    spec,
                    case_root,
                    preview_churn_requests=args.preview_churn_requests,
                )
                result["repetition"] = repetition + 1
                results.append(result)
            fixture_path.unlink(missing_ok=True)
            gc.collect()
        combined = {
            "schema_version": 1,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "host": _host_report(),
            "command": f"{sys.executable} tests/live_preview_baseline.py",
            "fixture_generation": (
                "User-provided image copied into temporary storage; no original image bytes are retained."
                if external_image
                else "Deterministic synthetic textures; no user images or network calls."
            ),
            "preview_churn_requests": args.preview_churn_requests,
            "repeat_count": args.repeat,
            "temporary_storage_removed_when_runner_exits": True,
            "cases": results,
        }
        encoded = json.dumps(combined, indent=2, sort_keys=True)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(encoded + "\n", encoding="utf-8")
            print(json.dumps({"report": str(args.report), "cases": len(results)}))
        else:
            print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
