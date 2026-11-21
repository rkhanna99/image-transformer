# Live-preview contracts and synthetic baseline

This document records the contracts passed to the preview implementation and a local, reproducible baseline. The runner creates deterministic synthetic inputs and keeps every image, source, job, and rendered output under a temporary directory. The JSON report from the 2026-11-20 run is at `/private/tmp/live-preview-baseline-20261120.json`; the fixture and output files were removed when the runner exited.

## Request contracts

### Temporary source registration and release

`POST /api/preview-sources` accepts multipart `image: File` and returns `201` with an opaque `source_id`, original filename, byte size, SHA-256, oriented width and height, format, expiry timestamp, and bounded-display URL. The source ID is a 32-character random storage handle. Its owner is the signed Flask browser-session workspace; the store keeps a hash of that owner.

`DELETE /api/preview-sources/<source_id>` returns `204` when release is accepted. A missing, expired, or foreign-workspace ID returns `404`. An active lease finishes before the source files are removed. The default idle expiry is 30 minutes. Store capacity is a retryable `429` with `Retry-After: 1`.

### Metadata preview bytes

`POST /api/previews/metadata` accepts JSON shaped like:

```json
{
  "source_id": "<opaque-source-id>",
  "revision": 12,
  "settings": {
    "photoName": "DSCF3269",
    "address": "Oeschinensee, Switzerland",
    "latitude": "46.4975",
    "longitude": "7.7149",
    "aspectRatio": "Default",
    "overlayStyle": "card",
    "themeTone": "linen-light",
    "showGpsCoordinates": true,
    "showColorStrip": true,
    "clientImageId": "<browser-draft-id>"
  }
}
```

It returns `200 image/jpeg`, with `X-Preview-Revision` and `X-Preview-Source` headers. It creates no job. A missing or expired source returns `404`; a busy render slot returns `429` with `Retry-After: 1`.

### Palette swatches and QR reference

`POST /api/previews/palette` accepts `{"source_id":"<opaque-source-id>","count":7}` and returns `200` JSON with `source_id`, `count`, and ordered `palette` entries `{ "hex": "#RRGGBB", "frequency": 0.25 }`. Counts must be integers from 1 through 32. This direct preview route creates no job.

`POST /api/qr-code` accepts multipart form fields `url`, `format`, `transparent_background`, and optionally `reference_source_id`. A staged reference is mutually exclusive with multipart `reference_image`. A successful response includes `image_data_url`, selected colors, palette colors, warnings, and dimensions. Staged references are limited to 10 MB and 25 megapixels; a reference larger than 25 megapixels is rejected with `400` before fitting colors.

### Generate manifests and correlation

`POST /process-images` accepts the image files in multipart `images` and a JSON `payload` whose `images` array preserves output order. Each item uses either a staged source ID or a multipart file index:

```json
{
  "images": [
    {
      "sourceId": "<opaque-source-id>",
      "clientImageId": "draft-a",
      "latitude": "0",
      "longitude": "0",
      "overlayStyle": "film"
    },
    {
      "fileIndex": 0,
      "clientImageId": "draft-b",
      "latitude": "0",
      "longitude": "0",
      "overlayStyle": "overlay"
    }
  ]
}
```

It returns `202` with a metadata job. `/api/jobs/<job-id>` returns outputs in manifest order and echoes each browser `clientImageId` as `client_image_id`. `sourceId` identifies temporary server storage; it is not a browser draft ID and is not output correlation. Before queueing, the endpoint copies staged bytes into job-owned storage, so the generated artifact and download survive preview-source release.

Border’s live preview is local: it derives geometry from the selected image’s oriented dimensions and sends no render request while the slider moves. Generate continues to use `POST /white-border` with multipart images and a payload containing `borderSize`, `aspectRatio`, and `clientImageIds`.

## Reproducing the baseline

```sh
LOKY_MAX_CPU_COUNT=4 PYTHONDONTWRITEBYTECODE=1 \
  /path/to/project-python tests/live_preview_baseline.py \
  --report /tmp/live-preview-baseline.json
```

The runner starts one fresh Python process per fixture. It measures source registration, the bounded display derivative, a cold Card preview, cold 32- and 7-color fits, a QR request using the staged 7-color reference, and a staged Metadata Generate through completed download. Per-process counters include source uploads and bytes, display decodes, full-size source `Image.load()` calls, EXIF extractions, analysis samples, palette fits, preview/export renderer calls, and jobs. Peak RSS is isolated per fixture; temporary disk usage is sampled over the source store, jobs, and output files. The load counter is a count of Pillow load calls at the original/oriented source dimensions, not a count of unique decoder invocations.

For a camera-originated image, pass `--image /path/to/photo.jpg` instead of `--fixture`. The runner copies the input into its disposable fixture directory, then removes that copy and all job/output files on exit. Its JSON report records raw and oriented dimensions, format, EXIF orientation, camera make/model, maker-note byte count, whether capture time/GPS exists (never GPS coordinates), timings, peak RSS/storage, and output hashes. It identifies the fixture as user-provided rather than synthetic. The large-camera measurement below used this path.

### Pre-implementation regression baseline

The repository's pre-live-preview commit is `e743794` (`Enhance metadata rendering and processing features`). Its tracked source was extracted without changing the current worktree and tested in the same provisioned Python environment:

```sh
mkdir -p /tmp/image-transformer-pre-live-head
git archive e743794 | tar -x -C /tmp/image-transformer-pre-live-head
cd /tmp/image-transformer-pre-live-head
LOKY_MAX_CPU_COUNT=4 PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_*.py' -q
```

Result on 2026-11-20: **45 tests passed, 0 failures** in 6.47 s. Two non-failing scikit-learn `ConvergenceWarning`s reported fewer distinct colors than requested in low-color fixtures; this matches the intended few-color test coverage. The baseline suite does not contain the later preview-source, preview-controller, or cross-tool browser tests. The current implementation's 75-test suite and browser checks are reported separately below. This comparison makes the pre-implementation failure count explicit rather than treating a successful performance-worker run as a test-suite baseline.

## 2026-11-20 synthetic-host results

Host: macOS 27.2.1 arm64, Python 3.12.8, Pillow 10.4.0, NumPy 1.26.4, scikit-learn 1.5.2, 14 logical CPUs. Each row is one cold run; these values are not percentiles. Latencies are in-process Flask test-client measurements and exclude browser paint and network transport.

| Fixture | Input → oriented | Upload | Display | Card preview | Palette 32 | Palette 7 | QR | Generate complete | Peak RSS | Peak temp disk |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Large camera-like JPEG | 7952×5000 → 7952×5000 | 8.70 MB | 186 ms | 1269 ms | 2868 ms | 1973 ms | 0.3 ms, rejected by QR pixel cap | 1585 ms | 1172 MB | 45.4 MB |
| EXIF-rotated portrait JPEG | 1800×1200 → 1200×1800 | 1.19 MB | 127 ms | 726 ms | 3358 ms | 537 ms | 15 ms | 224 ms | 338 MB | 7.9 MB |
| Transparent PNG | 1200×800 → 1200×800 | 2.98 MB | 234 ms | 453 ms | 2890 ms | 787 ms | 15 ms | 293 ms | 267 MB | 11.9 MB |
| Panorama JPEG | 6000×1200 → 6000×1200 | 2.76 MB | 63 ms | 922 ms | 1659 ms | 242 ms | 19 ms | 461 ms | 449 MB | 11.6 MB |
| Sparse-EXIF JPEG | 1600×1200 → 1600×1200 | 1.10 MB | 144 ms | 1114 ms | 3162 ms | 1625 ms | 13 ms | 170 ms | 325 MB | 7.9 MB |

Every case registered once, created one display derivative, extracted metadata once, built one 256-edge analysis sample, fit three palettes (Card six, Palette 32, Palette seven), rendered once for preview and once for export, and created one job. QR added zero fits when it could use the warmed seven-color palette; Generate added zero fits by reusing the warmed Card palette. The large case correctly returned `400` for QR because it exceeds the endpoint’s 25 MP limit. Every generated download succeeded after its temporary preview source was released.

The original 32-color fit exceeded the proposed 2.5 s cold target in four of five cases; the measured range was 1.66–3.36 s. The large synthetic case peaked at about 1.09 GiB RSS. Those measurements were made before T8 bounded numerical-library threads.

## T8 Palette follow-up

The baseline process inherited 14-thread BLAS/OpenMP pools on this 14-logical-CPU workstation even though the preview workload is intended to stay within four numerical threads. `processing_scripts/color_palette.py` now caps those pools at four. On a deterministic 256×256 RGB noise image, the same fixed-seed 32-color extractor completed in 3.46–3.79 s before the cap and 759 ms after it, returning 32 swatches in both cases.

The T8 Chrome run used a deterministic high-color 256×256 PNG, a local Flask server, and temporary storage. Count seven and nine prepared the analysis sample before the cold count-32 selection. The complete count-32 selection-to-paint took 1011.8 ms, including the UI settle delay, local request, fit, and paint. Ten revisits to the warmed seven-color result measured 34.1 ms p95. One 32-value slider drag issued one request and added one palette fit; Generate at 32 and seven added none. The preview, QR reference, and generated swatches retained the same order and frequencies, and the 32-color PNG contained 32 equal 200×200 tiles. These are workstation measurements, not deployment limits; the later T10 Docker run and resource configuration findings are recorded below.

## T10 four-thread baseline rerun

The five-fixture runner was repeated after setting the process-wide BLAS/OpenMP cap to four. The full report is `/private/tmp/live-preview-baseline-t10.json`. Host: macOS 27.2.1 arm64, Python 3.12.8, Pillow 10.4.0, NumPy 1.26.4, scikit-learn 1.5.2, 14 logical CPUs. These are single cold runs in fresh local worker processes, not deployment measurements or percentiles.

| Synthetic fixture | Palette 32 | Metadata preview | Generate complete | Peak RSS | Peak temporary storage |
| --- | ---: | ---: | ---: | ---: | ---: |
| Large camera-like JPEG, 39.76 MP | 587 ms | 555 ms | 1584 ms | 1137 MB | 45.4 MB |
| EXIF-rotated portrait JPEG | 828 ms | 384 ms | 218 ms | 319 MB | 7.9 MB |
| Transparent PNG | 632 ms | 211 ms | 274 ms | 262 MB | 11.9 MB |
| Panorama JPEG | 194 ms | 339 ms | 389 ms | 443 MB | 11.6 MB |
| Sparse-EXIF JPEG | 841 ms | 199 ms | 166 ms | 325 MB | 7.9 MB |

All five 32-color fits were under 0.85 s, and all five jobs downloaded after their preview sources were released. The large synthetic case still peaked at 1.14 GB RSS, so this local run does not justify a safe production container memory limit. At the time of this baseline run Docker was unavailable; a later T10 run against the user-started container is recorded below. No Compose CPU or memory limit is configured in `docker-compose.prod.yml`.

## T10 integrated checks and export contention

The full browser harness passed with temporary job, upload, and preview-source storage. It covered Metadata races and expiry, a 20-value local Border drag (18.3 ms p95 input-to-frame), Palette’s 32-color drag (1010.7 ms cold selection-to-paint; 34.3 ms p95 across ten cached revisits), staged QR references and Palette-to-QR reuse, saved and historical results, individual downloads, ZIP contents, lazy loading of the 3D inspector, and narrow-screen controls. Palette and QR reused one seven-color fit. The 3D inspector resource was absent until the print view opened, then its canvas rendered. The individual artifact and ZIP were fetched from the saved job, and the archive contained the expected output filenames.

Export contention used the deterministic 39.76 MP synthetic JPEG, three fresh worker processes per condition, and ten successful Metadata previews using different styles while each export ran. Reproduce with:

```sh
LOKY_MAX_CPU_COUNT=4 PYTHONDONTWRITEBYTECODE=1 /path/to/project-python tests/live_preview_baseline.py --fixture large_camera_like --repeat 3 --report /tmp/no-churn.json
LOKY_MAX_CPU_COUNT=4 PYTHONDONTWRITEBYTECODE=1 /path/to/project-python tests/live_preview_baseline.py --fixture large_camera_like --repeat 3 --preview-churn-requests 10 --report /tmp/with-churn.json
```

| Condition | Generate completion after admission (ms) | Median |
| --- | --- | ---: |
| No preview churn | 1590.8, 1635.9, 1640.2 | 1635.9 ms |
| Ten previews during export | 1689.1, 1673.5, 1661.4 | 1673.5 ms |

All 30 preview requests succeeded. Each churn run took 609.6–617.3 ms and overlapped Generate for 609.4–617.1 ms. The median increase was 2.3% on this workstation. This short synthetic comparison is directional only; it is not a deployment capacity guarantee or a percentile.

`test_export_survives_preview_source_expiry_after_job_admission` pauses the export worker after request admission, advances the preview-store clock until the staged source expires and is deleted, then resumes rendering. The job succeeds and its individual download remains available from job-owned bytes.

Full local regression on 2026-11-20: 75 Python tests passed; frontend TypeScript checking and the Vite production build passed. The build's app entry remains 256.53 kB (78.94 kB gzip) with Three.js in a lazy 537.68 kB chunk (133.02 kB gzip). `pnpm` is not installed locally, so checks used the installed `tsc` and `vite` binaries. Docker Compose configuration parses. A later T10 run against the user-started Docker service is recorded below; it verified that neither the active development container nor `docker-compose.prod.yml` has CPU or memory limits. Do not infer a safe production memory cap from the 1.14 GB workstation RSS or sparse Docker stats; T10's configuration check is complete, while a deployment-appropriate resource budget remains to be chosen.

## T10 active Docker Compose run

The user-started development service at `http://localhost:55000` returned `200 {"status":"ok"}` from `/healthz`. The active `image_transformer` container ran Python 3.11.18 from `image-transformer:dev`; Docker inspection showed no memory, memory-swap, NanoCPU, or CPU quota limits (`0`/unset). `docker-compose.prod.yml` also configures no CPU or memory limits. This verifies the configured state, but does not establish a safe production budget.

A disposable 39.76 MP synthetic JPEG was registered, previewed, exported, downloaded successfully, and removed with its unique job/source records. Without preview churn, Docker stats sampled 1.568 GiB. With ten Metadata preview requests overlapping the export, all previews succeeded and Generate completed 1761 ms after admission; Docker stats sampled 1.891 GiB. The churn lasted 531 ms and the test job folder occupied 33.7 MB before cleanup. These are sparse `docker stats` samples (not a high-frequency peak measurement); the displayed 7.748 GiB is host capacity because the container has no memory ceiling. The image was a deterministic synthetic fixture, not the user's camera photo.

Compose validation passed with `docker compose -f docker-compose.prod.yml config --quiet` and JSON config inspection. T10's configured-resource-cap check is complete: it found no caps and records that as a deployment risk. Choose and verify an appropriate CPU/memory budget for the actual deployment target before deployment; do not infer it from these development-container samples.

## T0 camera sample

On 2026-11-20 the runner processed an existing Fujifilm X-T50 upload, a 21,376,747-byte 7728×5152 JPEG with a capture timestamp and EXIF orientation 1. This was a different photograph from the canyon attachment. The benchmark copied it to disposable storage and made no network calls. Reproduce with the documented `--image` command and a local copy of `DSCF9713.jpg`. The JSON report for this run is at `/private/tmp/image-transformer-camera-gap-review.json`.

| Stage | Result |
| --- | --- |
| Register and prepare display | 28.6 ms to register, 345 ms to prepare the 1200×800 display image |
| Cold Card preview | 612 ms, 1200×960 JPEG |
| Cold Palette previews | 332 ms for 32 colors, 82.5 ms for seven |
| QR reference | HTTP 413, as expected for a file exceeding the 10 MiB limit |
| Generate | 13.8 ms for admission, 1878 ms from admission to completion |
| Download after source release | Release returned 204. Download returned 200 with a 21,473,586-byte, 8346×6672 Card artifact. |
| Resources | Peak process RSS 1,045,053,440 bytes. Sampled maximum temporary storage 65,814,046 bytes. |

The host and library versions matched the four-thread workstation run above. The counters recorded one upload, one EXIF extraction, one analysis sample, three fits (6, 32 and 7 colors) and one job. Generate reused the Card palette. The report includes hashes for both JPEG outputs. The original file had no GPS IFD or maker note in the EXIF read by Pillow.
