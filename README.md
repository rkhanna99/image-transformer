# Image Processing Toolkit

A Flask image-processing service with a React workspace for metadata compositions, white print borders, dominant-color palettes, and QR code generation. Metadata and Palette use bounded server renders for live previews; Border uses local browser geometry; QR previews use the existing encoder. Generate continues to create the full-resolution or downloadable artifact.
See [IMPLEMENTATION_HANDOFF.md](IMPLEMENTATION_HANDOFF.md) for the detailed frontend/backend contracts and safe test guidance.

## Local development

Use Python 3.11 and Node 22. Install the Python requirements and start Flask:

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
DEV=0 TOOLKIT_RELOAD=1 python app.py
```

In another terminal, use pnpm 10.34.3:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

Open `http://localhost:5173`. Vite proxies backend requests to `TOOLKIT_BACKEND_URL`, defaulting to `http://127.0.0.1:5000`. When using the development Compose service instead, set `TOOLKIT_BACKEND_URL=http://127.0.0.1:55000`. Frontend edits use Vite reload; `TOOLKIT_RELOAD=1` reloads Python source changes. Flask runs with `DEV=0` to avoid injecting its live-reload script into the React page.

Build the frontend for Flask with `cd frontend && pnpm build`; Vite writes the production bundle to `static/ui/`. Flask serves it at `/`, `/metadata`, `/border`, `/palette`, `/qr-code`, and `/results/<job_id>`. If the bundle is missing, those routes return HTTP 503.

## Docker

For development, `docker compose up --build` starts only Flask at `http://localhost:55000`; run Vite on the host as above. This service enables `TOOLKIT_RELOAD=1`, which restarts Python when backend source files change without injecting scripts into the React page. After changing Compose settings, run `docker compose up -d` to apply them. Without `TOOLKIT_RELOAD`, backend edits require restarting Flask; frontend hot reload alone does not reload the Python renderer.

For a standalone production deployment, use the independent production Compose file:

```sh
docker compose -f docker-compose.prod.yml up --build -d
```

It builds the React assets in a Node 22 stage and serves them from the Python runtime with one Gunicorn worker and four request threads. One application replica is required by the current in-process job queue.

Job records default to `data/jobs`. Generated files default to `data/artifacts/jobs`, outside the static tree. Set `TOOLKIT_UPLOAD_ROOT` to keep artifacts on a custom private root. Generic static serving is limited to `/static/ui/`. Saved image URLs keep their historical `/static/uploads/jobs/<job-id>/<filename>` form. The compatibility route serves only declared output or preview files from successful jobs. Download URLs accept declared outputs only, and ZIPs contain only the job's declared outputs.

On normal server shutdown, the app removes per-job artifact directories under `data/artifacts/jobs` (or `TOOLKIT_UPLOAD_ROOT`). Download any results you want to keep before stopping the app. If you need saved links to keep working, take a protected snapshot first. Development code reloads and Gunicorn worker recycling preserve downloads. Job JSON records remain available on disk. Saved-result and download routes return HTTP 410 when artifacts have expired. A forced kill can leave artifacts for the next normal shutdown. Production Compose retains the existing upload volume and mounts it privately at `/app/data/artifacts`, with `TOOLKIT_UPLOAD_ROOT=/app/data/artifacts/jobs`. Existing deployments should read the [run-config migration instructions](run-config.md#existing-volume-change-and-rollback) before changing the mount.

## Processing API

Uploads use multipart requests. The React client puts structured settings in a JSON `payload` form field and leaves multipart boundary generation to the browser. Metadata and border operations return HTTP 202 job records; clients poll their `status_url` while queued/running. Palette generation is synchronous at `POST /api/palette` and returns a completed job with swatch hex values and cluster frequencies. QR generation is synchronous at `POST /api/qr-code` and returns the generated image data URL and selected colors. Existing download and job-status routes remain available.

Metadata titles are limited to 500 characters and addresses to 1,000 characters in both live previews and Generate requests. Metadata requires an address or both latitude and longitude at export time. Live previews are also available for incomplete location drafts. Explicit coordinates take precedence over the address. Metadata and Border settings accept `Default`, the listed presets, or a custom positive integer `W:H` ratio with each term from 1 through 100,000. Border size is an integer from 0 to 50. Palette extraction supports 1–32 colors, ignores fully transparent pixels, samples a thumbnail up to 256 pixels per side, and uses ten deterministic K-means initializations ordered by cluster frequency. QR reference images remain limited to 10 MiB and 25 megapixels.

Direct uploads and staged sources accept JPEG, PNG, WebP, TIFF, BMP and GIF. AVIF is accepted when Pillow has both its AVIF decoder and encoder. The decoded format controls the stored input suffix. Missing and mismatched suffixes are replaced with a safe suffix. Matching JPEG (`.jpg` and `.jpeg`) and TIFF (`.tif` and `.tiff`) suffixes are preserved. Unsupported formats receive a controlled 400 response.

Pillow 13.0.0 was probed for matching decoders and encoders. AVIF, BMP, GIF, JPEG, PNG, TIFF and WebP passed direct and staged job checks. Other registry formats are not enabled because specialty writers can change dimensions or require format-specific modes. In the same probe, BLP and MSP rejected ordinary RGB images, WMF had no writer, and XBM rejected RGB images. DDS, DIB, ICNS, ICO, JPEG2000, PCX, PPM, QOI, SGI and TGA had low-level RGB writers but no end-to-end output contract.

The aggregate request body defaults to 256 MiB (`TOOLKIT_MAX_REQUEST_BYTES`). It includes multipart framing, files and fields. Two 100 MiB source files plus form data fit under the default. Three 100 MiB files exceed it. Each direct file and staged source defaults to 100 MiB (`TOOLKIT_PREVIEW_MAX_SOURCE_BYTES`). The pixel cap is the lower of 100 million pixels and Pillow's warning threshold (`TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS`). Pillow 13.0.0 sets that threshold to 89,478,485 pixels, so the effective default cap is 89,478,485 pixels. `TOOLKIT_MAX_FORM_MEMORY_BYTES` defaults to 1 MiB for each non-file form field. `TOOLKIT_MAX_FORM_PARTS` defaults to 128 multipart parts.

QR keeps a separate 10 MiB file cap and a 25 million pixel cap. Over-byte QR references return 413. The separate pixel rejection remains 400 for compatibility. Oversized API requests return a safe JSON error. The legacy Palette form keeps its HTML error page.

Intake checks stream size, decoded format, oriented dimensions and container extents before job admission. These checks do not decode the raster. They reject known truncated extents for JPEG, PNG, WebP, TIFF, BMP, GIF and AVIF. A structurally valid file can still contain damaged compressed pixels. The worker's normal image decode remains authoritative for that case.

Metadata offers four per-image styles: **Original**, **Card**, **Overlay**, and **Film**. All support a separate export light/dark appearance and switches for GPS coordinates and the color strip. Camera details come from real EXIF; absent values are omitted. Hiding GPS changes coordinate text only, and location is still required for processing. Appearance controls do not follow the application's dark mode.

Exports preserve the entire oriented photo at its native resolution. Card and Film add frames; Overlay places a translucent panel over the photo. For those three styles, `Default` keeps the natural composition dimensions. Explicit print ratios add centered padding around the completed design without cropping or resizing. Original retains its existing source-ratio print padding when `Default` is selected and remains the initial style. Editing any design setting requires Generate before downloading the updated result.

Metadata requests accept `overlayStyle` (`original`, `card`, `overlay`, `film`), `themeTone` (`linen-light`, `slate-dark`), `showGpsCoordinates`, and `showColorStrip`. Defaults are `original`, `linen-light`, `true`, and `true`. JSON visibility values must be booleans; legacy multipart fields accept `true`/`false` strings, including indexed batch fields. Each metadata output records these four settings in `metadata_options`; older saved outputs display as Original. The new renderers bundle Plus Jakarta Sans and JetBrains Mono with their licenses, so exporting needs no font downloads.

The React workspace starts empty and keeps the selected original in browser memory. The first Metadata or Palette preview stages that image on the server; QR stages an image only when it is selected as a reference. Preview sources are private to the browser session, expire after 30 minutes of inactivity, and are released when no longer needed. If staging is full, Generate falls back to the existing multipart upload. Border preview stays in the browser. Preview edits do not create jobs; only Generate does. Completed jobs use job-owned copies and remain available after preview-source expiry or refresh. Browser upload drafts are not restored from a saved job.

Live previews use one remote preview request at a time in the active editor, keeping only the latest pending settings. Repeated Metadata previews reuse EXIF and palette analysis; Palette preview and its PNG export reuse the exact fit. When a staged source expires, the browser registers it once again and retries; QR and Palette can also fall back to their multipart reference/original upload routes.

### Live preview API

- `POST /api/preview-sources` accepts an `image` multipart file and returns an opaque `source_id`, oriented dimensions, and expiry. IDs are scoped to a signed browser session. Storage defaults to 100 MB per image, 100 megapixels, 20 sources, 1 GB total, and 30 minutes idle expiry. `TOOLKIT_PREVIEW_ROOT`, `TOOLKIT_PREVIEW_TTL_SECONDS`, `TOOLKIT_PREVIEW_MAX_SOURCE_BYTES`, `TOOLKIT_PREVIEW_MAX_SOURCE_PIXELS`, `TOOLKIT_PREVIEW_MAX_TOTAL_BYTES`, and `TOOLKIT_PREVIEW_MAX_SOURCES` configure these limits.
- `DELETE /api/preview-sources/<source_id>` releases an idle temporary source. Active readers finish before storage is removed. `GET /api/preview-sources/<source_id>/display` returns a cached oriented PNG bounded to 1200 pixels on its long edge.
- `POST /api/previews/metadata` accepts JSON `{ "source_id", "revision", "settings" }` and returns a bounded JPEG. It does not create a job. Its input uses the same metadata design fields as export.
- `POST /api/previews/palette` accepts JSON `{ "source_id", "count" }` and returns the exact ordered hex colors and frequencies. The count is 1–32; it does not create a job.
- `/process-image` accepts either `image: File` or a staged `sourceId` in the JSON payload. `/process-images` accepts an ordered `images` manifest whose entries use either `sourceId` or `fileIndex` into the multipart `images` list. `/api/palette` accepts either an `image` file or `source_id`; `/api/qr-code` accepts either `reference_image` or `reference_source_id`.

Legacy multipart processing requests remain supported. Source IDs are temporary storage handles; `clientImageId` remains the browser-side output correlation ID. A job copies staged bytes into its own folder before queueing, so its processing and downloads do not depend on preview storage lifetime.

## Checks

Install the app and test-only requirements to run the full regression suite and actual QR scan checks:

```sh
pip install -r requirements.txt -r requirements-test.txt
python -m unittest discover -s tests -p 'test_*.py' -v
```

`requirements-test.txt` adds OpenCV for QR decoding in tests only; the production image continues to install `requirements.txt` alone.

The live-preview API contracts and workstation performance evidence are recorded in [LIVE_PREVIEW_BASELINE.md](LIVE_PREVIEW_BASELINE.md). Its image fixtures are synthetic and its memory measurements are not deployment limits; `docker-compose.prod.yml` currently does not set CPU or memory caps.

The API tests set job, upload, and preview-source storage to temporary directories before importing Flask, so test artifacts stay out of repository storage. The optional Chrome workflow uses the built UI and needs Node 22 and Chrome:

```sh
cd frontend && pnpm build
cd ..
node tests/qr_code_browser.cjs
```

The browser check starts Flask with temporary job, upload, and preview-source storage. It covers live Metadata settings, source expiry/re-registration, cross-tool request serialization, local Border geometry, Palette preview/PNG reuse, QR edits during an in-flight encode, downloaded-byte equality and URL decoding, saved and historical results, stale-download handling, and narrow-screen controls. Set `PYTHON` to the test environment's interpreter and optionally `TOOLKIT_SCREENSHOT_PATH` to save a screenshot. To check an already running disposable server, set `TOOLKIT_BASE_URL` to its local URL.
