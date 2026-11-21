from flask import Flask, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for
from werkzeug.utils import secure_filename
from werkzeug.exceptions import RequestEntityTooLarge
from livereload import Server
from contextlib import ExitStack
from functools import lru_cache
import os
from datetime import datetime, timezone
from io import BytesIO
import logging
import math
from pathlib import Path
import secrets
import shutil
import signal
import threading
import zipfile
from PIL import Image, UnidentifiedImageError

from services.image_upload_service import process_color_palette, process_color_palette_result, save_color_palette_result
from services.job_queue import JobQueue, JobStore
from services.job_uploads import clear_job_uploads, upload_root
from services.qr_code_service import (
    MAX_REFERENCE_BYTES,
    MAX_REFERENCE_PIXELS,
    generate_qr_code,
    normalize_hex_color,
    normalize_transparency,
    validate_destination_url,
)
from services.request_payloads import parse_batch_metadata_payload, parse_border_payload, parse_single_metadata_payload
from services.preview_source_store import (
    DEFAULT_MAX_SOURCE_BYTES,
    PreviewSourceCapacity,
    PreviewSourceInvalid,
    PreviewSourceNotFound,
    PreviewSourceStore,
    PreviewSourceTooLarge,
)
from services.preview_analysis import PreviewAnalysisCache
from processing_scripts.image_transformer import process_prepared_image
from processing_scripts.helpers import get_coordinates_from_address
from processing_scripts.metadata_renderers import MetadataRenderOptions
from processing_scripts.color_palette import palette_color_samples
from services.request_payloads import validate_ratio


app = Flask(__name__, static_folder="static", template_folder="templates")
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
logger = logging.getLogger("image_transformer.app")

app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600

PROJECT_ROOT = Path(__file__).resolve().parent
STATIC_UPLOAD_ROOT = upload_root()
JOB_STORE_ROOT = Path(os.getenv("TOOLKIT_JOB_STORE", str(PROJECT_ROOT / "data" / "jobs"))).resolve()
PREVIEW_SOURCE_ROOT = Path(
    os.getenv(
        "TOOLKIT_PREVIEW_ROOT",
        str(Path(os.getenv("TMPDIR", "/tmp")) / "image-transformer-preview-sources"),
    )
).resolve()

STATIC_UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
JOB_STORE_ROOT.mkdir(parents=True, exist_ok=True)

job_store = JobStore(str(JOB_STORE_ROOT))
preview_source_store = PreviewSourceStore(
    PREVIEW_SOURCE_ROOT,
    idle_ttl_seconds=int(os.getenv("TOOLKIT_PREVIEW_TTL_SECONDS", 30 * 60)),
    max_source_bytes=int(os.getenv("TOOLKIT_PREVIEW_MAX_SOURCE_BYTES", DEFAULT_MAX_SOURCE_BYTES)),
    max_source_pixels=int(os.getenv("TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS", 100_000_000)),
    max_total_bytes=int(os.getenv("TOOLKIT_PREVIEW_MAX_TOTAL_BYTES", 1024 * 1024 * 1024)),
    max_sources=int(os.getenv("TOOLKIT_PREVIEW_MAX_SOURCES", 20)),
    display_max_edge=int(os.getenv("TOOLKIT_PREVIEW_DISPLAY_MAX_EDGE", 1200)),
)
preview_analysis_cache = PreviewAnalysisCache(preview_source_store)
preview_compute_slot = threading.BoundedSemaphore(1)
# Expensive palette fits and metadata composition renders have separate
# budgets. A cold analysis must not hold up a warm, lightweight style render.
metadata_preview_slot = threading.BoundedSemaphore(1)
# The Werkzeug reloader's parent never serves jobs. Run recovery and background
# maintenance in its serving child, or normally for WSGI and tests.
DEV_MODE = os.getenv("DEV", os.getenv("FLASK_ENV", "")).lower() in ("1", "true", "dev", "development")
PYTHON_RELOAD = not DEV_MODE and os.getenv("TOOLKIT_RELOAD", "0").lower() in ("1", "true")
SERVES_REQUESTS = not (__name__ == "__main__" and PYTHON_RELOAD) or os.getenv("WERKZEUG_RUN_MAIN") == "true"
if SERVES_REQUESTS:
    job_store.mark_incomplete_jobs_failed()
job_queue = JobQueue(job_store)
if SERVES_REQUESTS:
    preview_source_store.start_expiry_sweeper()


if os.getenv("TOOLKIT_TEST_METRICS") == "1":
    @app.get("/__test__/preview-metrics")
    def preview_test_metrics():
        return jsonify({
            "sources": preview_source_store.metrics,
            "analysis": preview_analysis_cache.metrics,
            "jobs": len(list(job_store.root.glob("*.json"))),
        })


@lru_cache(maxsize=256)
def _cached_location_lookup(normalized_address: str) -> tuple[float, float]:
    """Cache successful committed-address lookups without occupying render slots."""
    return get_coordinates_from_address(normalized_address)


def build_job_file_urls(job_id: str, outputs: list[dict]) -> tuple[list[str], list[str], list[str]]:
    preview_urls = []
    image_urls = []
    filenames = []
    for output in outputs:
        filename = output["output_filename"]
        preview_filename = output.get("preview_filename", filename)
        preview_urls.append(url_for("job_asset", job_id=job_id, filename=preview_filename))
        image_urls.append(url_for("job_asset", job_id=job_id, filename=filename))
        filenames.append(filename)
    return preview_urls, image_urls, filenames


def serialize_job(job: dict) -> dict:
    payload = dict(job)
    outputs = payload.get("outputs", [])
    preview_urls, image_urls, filenames = build_job_file_urls(job["id"], outputs)
    payload["preview_urls"] = preview_urls
    payload["image_urls"] = image_urls
    payload["download_filenames"] = filenames
    payload["results_page_url"] = url_for("results_page", job_id=job["id"])
    payload["status_url"] = url_for("job_status", job_id=job["id"])
    return payload


def create_job_folder(job_id: str) -> Path:
    job_folder = STATIC_UPLOAD_ROOT / job_id
    job_folder.mkdir(parents=True, exist_ok=True)
    return job_folder


def save_uploaded_files(files, job_folder: Path, client_ids: list[str] | None = None) -> list[dict]:
    saved_items = []
    for index, file in enumerate(files):
        if not file or file.filename == "":
            continue
        original_filename = secure_filename(file.filename)
        if not original_filename or original_filename in {".", ".."}:
            original_filename = f"image_{index + 1}"
        input_filename = secure_filename(f"input_{index + 1}_{os.urandom(8).hex()}_{original_filename}")
        input_path = job_folder / input_filename
        file.save(input_path)
        saved_item = {
            "original_filename": original_filename,
            "input_filename": input_filename,
            "input_path": str(input_path),
        }
        if client_ids is not None:
            saved_item["client_image_id"] = client_ids[index]
        saved_items.append(saved_item)
    return saved_items


def save_staged_source(source, job_folder: Path, index: int) -> dict:
    original_filename = secure_filename(source.original_filename) or f"image_{index + 1}"
    input_filename = secure_filename(f"input_{index + 1}_{os.urandom(8).hex()}_{original_filename}")
    input_path = job_folder / input_filename
    shutil.copyfile(source.original_path, input_path)
    return {
        "original_filename": original_filename,
        "input_filename": input_filename,
        "input_path": str(input_path),
    }


def discard_unsubmitted_job(job_id: str, job_folder: Path) -> None:
    job_store.delete_job(job_id)
    shutil.rmtree(job_folder, ignore_errors=True)


def preview_workspace_id() -> str:
    workspace_id = session.get("preview_workspace_id")
    if not isinstance(workspace_id, str):
        workspace_id = secrets.token_urlsafe(32)
        session["preview_workspace_id"] = workspace_id
    return workspace_id


@app.post("/api/preview-sources")
def register_preview_source():
    request.max_content_length = preview_source_store.max_source_bytes + 128 * 1024
    try:
        image = request.files.get("image")
    except RequestEntityTooLarge:
        limit_megabytes = max(1, preview_source_store.max_source_bytes // (1024 * 1024))
        return jsonify({"error": f"Preview source images must be {limit_megabytes} MB or smaller."}), 413
    if image is None or not image.filename:
        return jsonify({"error": "Please select an image."}), 400

    try:
        source = preview_source_store.register(image.stream, image.filename, preview_workspace_id())
    except PreviewSourceTooLarge as exc:
        return jsonify({"error": str(exc)}), 413
    except PreviewSourceCapacity as exc:
        response = jsonify({"error": str(exc)})
        response.status_code = 429
        response.headers["Retry-After"] = "1"
        return response
    except PreviewSourceInvalid as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({
        "source_id": source.source_id,
        "original_filename": source.original_filename,
        "byte_size": source.byte_size,
        "sha256": source.sha256,
        "width": source.width,
        "height": source.height,
        "format": source.image_format,
        "expires_at": datetime.fromtimestamp(source.expires_at, timezone.utc).isoformat(),
        "display_url": url_for("preview_source_display", source_id=source.source_id),
    }), 201


@app.get("/api/preview-sources/<source_id>/display")
def preview_source_display(source_id: str):
    try:
        with preview_source_store.lease(source_id, preview_workspace_id()) as source:
            display_path = get_preview_display_path(source)
            response = send_file(display_path, mimetype="image/png", max_age=0, conditional=False)
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
    except PreviewSourceNotFound as exc:
        return jsonify({"error": str(exc)}), 404
    except PreviewSourceCapacity as exc:
        response = jsonify({"error": str(exc)})
        response.status_code = 429
        response.headers["Retry-After"] = "1"
        return response
    except (OSError, UnidentifiedImageError) as exc:
        logger.warning("Could not render preview source id=%s: %s", source_id, exc)
        return jsonify({"error": "Unable to decode this image for preview."}), 400


def get_preview_display_path(source):
    if source.display_path and source.display_path.is_file():
        return preview_source_store.create_display_image(source)
    if not preview_compute_slot.acquire(blocking=False):
        raise PreviewSourceCapacity("An image is being prepared. Try again shortly.")
    try:
        return preview_source_store.create_display_image(source)
    finally:
        preview_compute_slot.release()


@app.delete("/api/preview-sources/<source_id>")
def release_preview_source(source_id: str):
    if not preview_source_store.release(source_id, preview_workspace_id()):
        return jsonify({"error": "Preview source not found."}), 404
    return "", 204


@app.post("/api/previews/metadata")
def metadata_preview():
    request.max_content_length = 64 * 1024
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Preview request must be a JSON object."}), 400
    source_id = payload.get("source_id")
    revision = payload.get("revision", "")
    settings = payload.get("settings", {})
    if not isinstance(source_id, str) or not isinstance(settings, dict):
        return jsonify({"error": "A preview source and settings object are required."}), 400
    if not isinstance(revision, (str, int)) or len(str(revision)) > 128:
        return jsonify({"error": "Preview revision is invalid."}), 400

    try:
        title = settings.get("photoName", "")
        address = settings.get("address", "")
        if not isinstance(title, str) or len(title) > 500:
            raise ValueError("Photo title must be 500 characters or fewer.")
        if not isinstance(address, str) or len(address) > 1000:
            raise ValueError("Address must be 1000 characters or fewer.")
        options = MetadataRenderOptions.from_mapping(settings)
        normalized_ratio = validate_ratio(
            settings.get("aspectRatio", "Default"),
            settings.get("customAspectRatio"),
        )
        ratio = None if normalized_ratio == "Default" else tuple(
            int(value) for value in normalized_ratio.split(":")
        )
        latitude_text = settings.get("latitude", "")
        longitude_text = settings.get("longitude", "")
        if not isinstance(latitude_text, str) or not isinstance(longitude_text, str):
            raise ValueError("Coordinates must be text.")
        coordinates = None
        if latitude_text.strip() and longitude_text.strip():
            latitude, longitude = float(latitude_text), float(longitude_text)
            if not math.isfinite(latitude) or not -90 <= latitude <= 90:
                raise ValueError("Latitude must be between -90 and 90.")
            if not math.isfinite(longitude) or not -180 <= longitude <= 180:
                raise ValueError("Longitude must be between -180 and 180.")
            coordinates = latitude, longitude
    except (TypeError, ValueError, OverflowError) as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        with preview_source_store.lease(source_id, preview_workspace_id()) as source:
            display_path = get_preview_display_path(source)
            with Image.open(display_path) as display:
                photo = display.copy()
            metadata = preview_analysis_cache.metadata(
                source,
                *(coordinates if coordinates is not None else (None, None)),
            )
            palette = None
            if options.show_color_strip:
                palette = preview_analysis_cache.cached_palette(
                    source.source_id,
                    original_style=options.style == "original",
                    count=7 if options.style == "original" else 6,
                )
                if palette is None:
                    if not preview_compute_slot.acquire(blocking=False):
                        response = jsonify({"error": "A preview is already processing. Try again shortly."})
                        response.status_code = 429
                        response.headers["Retry-After"] = "1"
                        return response
                    try:
                        palette = preview_analysis_cache.palette(
                            source,
                            original_style=options.style == "original",
                            count=7 if options.style == "original" else 6,
                        )
                    finally:
                        preview_compute_slot.release()
            if not metadata_preview_slot.acquire(blocking=False):
                response = jsonify({"error": "A metadata preview is already rendering. Try again shortly."})
                response.status_code = 429
                response.headers["Retry-After"] = "1"
                return response
            try:
                rendered = process_prepared_image(
                    photo,
                    metadata,
                    palette,
                    photo_title=title.strip() or None,
                    location_label=address.strip(),
                    original_filename=source.original_filename,
                    print_aspect_ratio=ratio,
                    render_options=options,
                    max_preview_dimension=1200,
                    original_photo_width=source.width,
                )
            finally:
                metadata_preview_slot.release()
            output = BytesIO()
            rendered.save(output, format="JPEG", quality=82, optimize=False)
            output.seek(0)
            response = send_file(
                output,
                mimetype="image/jpeg",
                download_name="metadata-preview.jpg",
                max_age=0,
                conditional=False,
            )
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Preview-Revision"] = str(revision)
            response.headers["X-Preview-Source"] = source.source_id
            return response
    except PreviewSourceNotFound as exc:
        return jsonify({"error": str(exc)}), 404
    except PreviewSourceCapacity as exc:
        response = jsonify({"error": str(exc)})
        response.status_code = 429
        response.headers["Retry-After"] = "1"
        return response
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        logger.warning("Metadata preview failed for source id=%s: %s", source_id, exc)
        return jsonify({"error": "Unable to render this metadata preview."}), 400


@app.post("/api/location/resolve")
def resolve_location():
    """Resolve an address committed from the Metadata editor."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Location request must be a JSON object."}), 400
    address = payload.get("address")
    if not isinstance(address, str) or len(address) > 1000:
        return jsonify({"error": "Address must be text with 1000 characters or fewer."}), 400
    normalized = " ".join(address.split())
    if not normalized:
        return jsonify({"error": "Enter an address or a complete latitude and longitude pair."}), 400
    try:
        latitude, longitude = _cached_location_lookup(normalized.casefold())
        if not math.isfinite(latitude) or not -90 <= latitude <= 90:
            raise ValueError("The address returned an invalid latitude.")
        if not math.isfinite(longitude) or not -180 <= longitude <= 180:
            raise ValueError("The address returned an invalid longitude.")
        return jsonify({"latitude": latitude, "longitude": longitude})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        logger.exception("Address lookup failed")
        return jsonify({"error": "Could not look up this address. Check your connection and try again."}), 502


@app.route("/")
def home():
    return frontend_shell()


@app.get("/healthz")
def healthcheck():
    return jsonify({"status": "ok"})


@app.get("/static/uploads/jobs/<job_id>/<path:filename>")
def job_asset(job_id: str, filename: str):
    return send_from_directory(str(STATIC_UPLOAD_ROOT / job_id), filename)


def frontend_shell():
    index_path = PROJECT_ROOT / "static" / "ui" / "index.html"
    if not index_path.is_file():
        return "The frontend build is missing. Build the React application and try again.", 503
    response = send_from_directory(index_path.parent, index_path.name)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/metadata")
def upload_form():
    return frontend_shell()


@app.route("/border")
def border_form():
    return frontend_shell()


@app.route('/palette', methods=['GET', 'POST'])
def palette_form():
    if request.method == 'GET':
        return frontend_shell()

    num_colors = request.form.get('num_colors', '')

    def form_error(message):
        return render_template('palette.html', error=message, num_colors=num_colors), 400

    try:
        num_colors = int(num_colors)
    except ValueError:
        return form_error('Choose a whole number of colors between 1 and 32.')
    if not 1 <= num_colors <= 32:
        return form_error('Choose a whole number of colors between 1 and 32.')

    image = request.files.get('image')
    if not image or not image.filename:
        return form_error('Please select an image.')

    job = job_store.create_job(job_type="palette", source="palette", total_items=1)
    job_folder = create_job_folder(job["id"])
    try:
        output_path = process_color_palette(image, num_colors, str(job_folder))
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        job_store.update_job(job["id"], status="failed", error=str(exc))
        return form_error('Unable to read this image. Please upload a valid, supported image file.')

    filename = os.path.basename(output_path)
    job_store.update_job(
        job["id"], status="succeeded", outputs=[{
            "input_filename": secure_filename(image.filename),
            "output_filename": filename,
            "output_path": output_path,
            "preview_filename": filename,
            "preview_path": output_path,
        }],
    )
    return redirect(url_for('results_page', job_id=job["id"]))


@app.post("/api/palette")
def palette_api():
    image = request.files.get("image")
    source_id = request.form.get("source_id")
    if source_id and image and image.filename:
        return jsonify({"error": "Provide either an uploaded image or a staged source, not both."}), 400
    if not source_id and (not image or not image.filename):
        return jsonify({"error": "Please select an image."}), 400
    try:
        raw_count = request.form.get("num_colors", "7")
        count = int(raw_count)
        if str(raw_count).strip() != str(count) or not 1 <= count <= 32:
            raise ValueError("Choose a whole number of colors between 1 and 32.")
        client_id = request.form.get("clientImageId") or None
        if client_id is not None and len(client_id) > 128:
            raise ValueError("clientImageId must be 128 characters or fewer")
    except (TypeError, ValueError) as exc:
        message = str(exc) or "Choose a whole number of colors between 1 and 32."
        return jsonify({"error": message}), 400

    try:
        if source_id:
            with preview_source_store.lease(source_id, preview_workspace_id()) as source:
                palette = preview_analysis_cache.palette(source, original_style=False, count=count)
                input_filename = source.original_filename
                job = job_store.create_job(job_type="palette", source="palette", total_items=1)
                job_folder = create_job_folder(job["id"])
                result = save_color_palette_result(palette, str(job_folder))
        else:
            input_filename = secure_filename(image.filename)
            job = job_store.create_job(job_type="palette", source="palette", total_items=1)
            job_folder = create_job_folder(job["id"])
            result = process_color_palette_result(image, count, str(job_folder))
    except PreviewSourceNotFound as exc:
        return jsonify({"error": str(exc)}), 404
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        if "job" in locals():
            job_store.update_job(job["id"], status="failed", error=str(exc))
        return jsonify({"error": "Unable to read this image. Please upload a valid, supported image file."}), 400

    filename = os.path.basename(result["output_path"])
    output = {
        "input_filename": input_filename,
        "output_filename": filename,
        "output_path": result["output_path"],
        "preview_filename": filename,
        "preview_path": result["output_path"],
        "client_image_id": client_id,
    }
    job = job_store.update_job(
        job["id"], status="succeeded", outputs=[output],
        palette=result["palette"], error=None,
    )
    return jsonify(serialize_job(job)), 200


@app.post("/api/previews/palette")
def palette_preview_api():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Preview payload must be a JSON object."}), 400
    source_id = payload.get("source_id")
    count = payload.get("count")
    if not isinstance(source_id, str):
        return jsonify({"error": "A preview source is required."}), 400
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 32:
        return jsonify({"error": "Choose a whole number of colors between 1 and 32."}), 400
    try:
        with preview_source_store.lease(source_id, preview_workspace_id()) as source:
            palette = preview_analysis_cache.cached_palette(source_id, original_style=False, count=count)
            if palette is None:
                if not preview_compute_slot.acquire(blocking=False):
                    response = jsonify({"error": "A preview is already processing. Try again shortly."})
                    response.status_code = 429
                    response.headers["Retry-After"] = "1"
                    return response
                try:
                    palette = preview_analysis_cache.palette(source, original_style=False, count=count)
                finally:
                    preview_compute_slot.release()
            colors = [
                {"hex": "#{:02X}{:02X}{:02X}".format(*rgb), "frequency": frequency}
                for rgb, frequency in palette_color_samples(palette)
            ]
            return jsonify({"source_id": source_id, "count": count, "palette": colors})
    except PreviewSourceNotFound as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.get('/qr-code')
def qr_code_form():
    return frontend_shell()


@app.post('/api/qr-code')
def qr_code_endpoint():
    try:
        request.max_content_length = MAX_REFERENCE_BYTES + 128 * 1024
    except AttributeError:
        # Older Werkzeug versions cannot set a per-request body limit.
        pass
    # Check the multipart envelope before Werkzeug parses the uploaded body.
    if request.content_length is not None and request.content_length > MAX_REFERENCE_BYTES + 128 * 1024:
        return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413

    try:
        reference_image = request.files.get('reference_image')
        form = request.form
    except RequestEntityTooLarge:
        return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413

    if reference_image and not reference_image.filename:
        reference_image = None
    reference_source_id = form.get("reference_source_id")
    if reference_source_id and reference_image:
        return jsonify({"error": "Provide either an uploaded reference or a staged source, not both."}), 400

    try:
        destination_url = validate_destination_url(form.get("url"))
        foreground = normalize_hex_color(form.get("foreground"), "Foreground")
        background = normalize_hex_color(form.get("background"), "Background")
        export_format = (form.get("format") or "png").lower()
        if export_format not in {"png", "jpeg"}:
            raise ValueError("Format must be PNG or JPEG.")
        transparent = normalize_transparency(form.get("transparent_background"))
        if transparent and export_format != "png":
            raise ValueError("Transparent backgrounds require PNG format.")

        if reference_source_id:
            with preview_source_store.lease(reference_source_id, preview_workspace_id()) as source:
                if source.byte_size > MAX_REFERENCE_BYTES:
                    return jsonify({"error": "Reference images must be 10 MB or smaller."}), 413
                if source.width * source.height > MAX_REFERENCE_PIXELS:
                    raise ValueError("Reference images must contain 25 megapixels or fewer.")
                palette = preview_analysis_cache.cached_palette(source.source_id, original_style=False, count=7)
                if palette is None:
                    if not preview_compute_slot.acquire(blocking=False):
                        response = jsonify({"error": "A preview is already processing. Try again shortly."})
                        response.status_code = 429
                        response.headers["Retry-After"] = "1"
                        return response
                    try:
                        try:
                            palette = preview_analysis_cache.palette(source, original_style=False, count=7)
                        except ValueError as exc:
                            if str(exc) != "The image has no visible pixels.":
                                raise
                            palette_samples = []
                        else:
                            palette_samples = palette_color_samples(palette)
                    finally:
                        preview_compute_slot.release()
                else:
                    palette_samples = palette_color_samples(palette)
            result = generate_qr_code(
                destination_url=destination_url,
                foreground=foreground,
                background=background,
                export_format=export_format,
                transparent_background=transparent,
                reference_palette_samples=palette_samples,
            )
        else:
            result = generate_qr_code(
                destination_url=destination_url,
                reference_image=reference_image,
                foreground=foreground,
                background=background,
                export_format=export_format,
                transparent_background=transparent,
            )
    except PreviewSourceNotFound as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify(result)


@app.post("/process-image")
def process_image_endpoint():
    try:
        payload = parse_single_metadata_payload(request.form)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    file = request.files.get("image")
    if file is not None and not file.filename:
        file = None
    if payload.sourceId and file:
        return jsonify({"error": "Provide either an uploaded image or a staged source, not both"}), 400
    if not payload.sourceId and not file:
        return jsonify({"error": "No file uploaded"}), 400

    with ExitStack() as leases:
        try:
            source = leases.enter_context(
                preview_source_store.lease(payload.sourceId, preview_workspace_id())
            ) if payload.sourceId else None
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404

        job = job_store.create_job(job_type="metadata", source="metadata", total_items=1)
        job_folder = create_job_folder(job["id"])
        try:
            options = MetadataRenderOptions.from_mapping(payload.as_form())
            saved_item = (
                save_staged_source(source, job_folder, 0)
                if source is not None
                else save_uploaded_files([file], job_folder)[0]
            )
            item = {
                **saved_item,
                "form": payload.as_form(),
                "client_image_id": payload.clientImageId,
            }
            if source is not None:
                item["prepared_metadata"] = preview_analysis_cache.raw_metadata(source)
                if options.show_color_strip:
                    item["prepared_palette"] = preview_analysis_cache.cached_palette(
                        source.source_id,
                        original_style=options.style == "original",
                        count=7 if options.style == "original" else 6,
                    )
            items = [item]
            logger.info("Submitting metadata job_id=%s items=%s source=single", job["id"], len(items))
            job_queue.submit_metadata_job(job["id"], str(job_folder), items)
        except Exception:
            discard_unsubmitted_job(job["id"], job_folder)
            raise
    created_job = job_queue.refresh_job(job["id"]) or job
    return jsonify(serialize_job(created_job)), 202


@app.post("/process-images")
def process_images_endpoint():
    files = request.files.getlist("images")
    files = [file for file in files if file and file.filename]
    if any(not file.filename for file in request.files.getlist("images")):
        return jsonify({"error": "Select a valid file for every image"}), 400
    try:
        payload = parse_batch_metadata_payload(request.form, len(files))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not payload.images:
        return jsonify({"error": "At least one image is required"}), 400

    with ExitStack() as leases:
        staged_sources = {}
        try:
            for source_id in dict.fromkeys(image.sourceId for image in payload.images if image.sourceId):
                staged_sources[source_id] = leases.enter_context(
                    preview_source_store.lease(source_id, preview_workspace_id())
                )
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404

        job = job_store.create_job(job_type="metadata", source="metadata", total_items=len(payload.images))
        job_folder = create_job_folder(job["id"])
        try:
            saved_items = save_uploaded_files(files, job_folder)
            uploaded_by_index = {index: item for index, item in enumerate(saved_items)}
            items = []
            for index, image_payload in enumerate(payload.images):
                if image_payload.sourceId:
                    saved_item = save_staged_source(staged_sources[image_payload.sourceId], job_folder, index)
                    options = MetadataRenderOptions.from_mapping(image_payload.as_form())
                    saved_item["prepared_metadata"] = preview_analysis_cache.raw_metadata(
                        staged_sources[image_payload.sourceId]
                    )
                    if options.show_color_strip:
                        saved_item["prepared_palette"] = preview_analysis_cache.cached_palette(
                            staged_sources[image_payload.sourceId].source_id,
                            original_style=options.style == "original",
                            count=7 if options.style == "original" else 6,
                        )
                else:
                    saved_item = uploaded_by_index[image_payload.fileIndex]
                items.append({
                    **saved_item,
                    "form": image_payload.as_form(),
                    "client_image_id": image_payload.clientImageId,
                })

            logger.info("Submitting metadata job_id=%s items=%s source=batch", job["id"], len(items))
            job_queue.submit_metadata_job(job["id"], str(job_folder), items)
        except Exception:
            discard_unsubmitted_job(job["id"], job_folder)
            raise
    created_job = job_queue.refresh_job(job["id"]) or job
    return jsonify(serialize_job(created_job)), 202


@app.post("/white-border")
def white_border_endpoint():
    files = request.files.getlist("images")
    if any(not file.filename for file in files):
        return jsonify({"error": "Select a valid file for every image"}), 400

    try:
        payload = parse_border_payload(request.form, len(files))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if payload.sourceIds is None and not files:
        return jsonify({"error": "No file uploaded"}), 400

    with ExitStack() as leases:
        staged_sources = {}
        try:
            for source_id in dict.fromkeys(value for value in (payload.sourceIds or []) if value):
                staged_sources[source_id] = leases.enter_context(
                    preview_source_store.lease(source_id, preview_workspace_id())
                )
        except PreviewSourceNotFound as exc:
            return jsonify({"error": str(exc)}), 404

        job = job_store.create_job(job_type="border", source="border", total_items=(
            len(payload.sourceIds) if payload.sourceIds is not None else len(files)
        ))
        job_folder = create_job_folder(job["id"])
        try:
            uploaded_items = save_uploaded_files(
                files,
                job_folder,
                payload.clientImageIds if payload.sourceIds is None else None,
            )
            items = []
            if payload.sourceIds is None:
                items = uploaded_items
            else:
                uploaded_by_index = {index: item for index, item in enumerate(uploaded_items)}
                file_index = 0
                for index, source_id in enumerate(payload.sourceIds):
                    if source_id:
                        item = save_staged_source(staged_sources[source_id], job_folder, index)
                    else:
                        item = uploaded_by_index[file_index]
                        file_index += 1
                    if payload.clientImageIds is not None:
                        item["client_image_id"] = payload.clientImageIds[index]
                    items.append(item)
            logger.info(
                "Submitting border job_id=%s items=%s border_size=%s aspect_ratio=%s",
                job["id"],
                len(items),
                payload.borderSize,
                payload.aspectRatio,
            )
            job_queue.submit_border_job(job["id"], str(job_folder), items, payload.borderSize, payload.aspectRatio)
        except Exception:
            discard_unsubmitted_job(job["id"], job_folder)
            raise
    created_job = job_queue.refresh_job(job["id"]) or job
    return jsonify(serialize_job(created_job)), 202


def job_artifacts_expired(job: dict) -> bool:
    return (
        job["status"] == "succeeded"
        and bool(job.get("outputs"))
        and not (STATIC_UPLOAD_ROOT / job["id"]).is_dir()
    )


def expired_artifacts_response():
    return jsonify({"error": "These job files are no longer available. Upload the original and generate again."}), 410


@app.get("/api/jobs/<job_id>")
def job_status(job_id: str):
    job = job_queue.refresh_job(job_id)
    if job is None:
        return jsonify({"error": "Job not found"}), 404
    if job_artifacts_expired(job):
        return expired_artifacts_response()
    return jsonify(serialize_job(job))


@app.get("/results")
def legacy_results_page():
    return redirect(url_for("home"))


@app.get("/results/<job_id>")
def results_page(job_id: str):
    return frontend_shell()


@app.get("/download/<job_id>/<filename>")
def download_file(job_id: str, filename: str):
    job = job_store.load_job(job_id)
    if job is None:
        return redirect(url_for("home"))
    if job_artifacts_expired(job):
        return expired_artifacts_response()
    return send_from_directory(str(STATIC_UPLOAD_ROOT / job_id), filename, as_attachment=True)


@app.get("/download-all/<job_id>")
def download_all_files(job_id: str):
    job = job_store.load_job(job_id)
    if job is None:
        return redirect(url_for("home"))
    if job_artifacts_expired(job):
        return expired_artifacts_response()

    outputs = job.get("outputs", [])
    if not outputs:
        return redirect(url_for("results_page", job_id=job_id))

    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
        for output in outputs:
            filename = output["output_filename"]
            file_path = STATIC_UPLOAD_ROOT / job_id / filename
            if file_path.exists():
                zip_file.write(file_path, arcname=filename)

    zip_buffer.seek(0)
    return send_file(
        zip_buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"processed_images_{job_id}.zip",
    )


def run_server():
    # Development vs production behavior is controlled by the DEV env var.
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

    HOST = os.getenv("HOST", "0.0.0.0")
    PORT = int(os.getenv("PORT", 5000))

    if DEV_MODE:
        logger.info("Starting development server with live reload enabled")
        server = Server(app.wsgi_app)
        server.watch("templates/*.html")
        server.watch("templates/**/*.html")
        server.watch("static/css/*.css")
        server.watch("static/js/*.js")
        server.watch("static/**/*.css")
        server.watch("static/**/*.js")
        server.serve(host=HOST, debug=os.getenv("FLASK_DEBUG", "true").lower() in ("1", "true"), port=PORT)
    else:
        # In production we expect a WSGI server (gunicorn/uWSGI) to run the app.
        # Provide a minimal fallback if someone runs `python app.py` in prod.
        logger.info("Starting Flask server with Python reload %s", "enabled" if PYTHON_RELOAD else "disabled")
        app.run(host=HOST, port=PORT, use_reloader=PYTHON_RELOAD, reloader_type="stat")


if __name__ == "__main__":
    def stop_server(_signal, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop_server)
    try:
        run_server()
    except SystemExit as exc:
        if exc.code not in (None, 0):
            raise
    except KeyboardInterrupt:
        pass
    # Werkzeug's parent waits for its child to exit. Only the parent clears
    # artifacts, so a source-code reload preserves downloads.
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        job_queue.executor.shutdown(wait=True, cancel_futures=True)
        clear_job_uploads(STATIC_UPLOAD_ROOT)
