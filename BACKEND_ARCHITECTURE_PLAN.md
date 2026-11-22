# Backend architecture and migration plan

Make `app.py` the entry point and give each backend feature a Flask router, a service that owns the operation, and models for the data it exchanges. For example, adding a metadata export option should touch the request model, the renderer, and their tests. It should take no knowledge of Gunicorn startup or download routing.

The migration unit is one working feature. Keep the React client, public HTTP contracts, on-disk records, and single-process deployment compatible at each merge. The target uses the existing Flask app, thread pool, filesystem stores, and image processors.

## Implementation progress

The restructure is implemented. `app.py` is now a WSGI/CLI entry point, `application.py` owns Flask app construction, and `runtime.py` creates isolated services and owns their lifecycle. All public feature routes are registered through blueprints. Job commands and persisted record types have model modules; storage, submission, workers, results, previews, location, palette exports, and QR generation have dedicated service modules. The old `services/request_payloads.py` import shim has been removed. HTTP paths, response behavior, job JSON, and artifact layout remain compatible.

## Implemented ownership boundaries

| Code | Responsibilities that belong together | Responsibilities to extract |
| --- | --- | --- |
| [app.py](app.py), [application.py](application.py), [runtime.py](runtime.py) | Entry point, Flask configuration and blueprint registration, per-app dependency construction and lifecycle | Feature handlers and business operations now live in their owning routers and services. `app.py` has no route declarations. |
| [models/commands.py](models/commands.py) | Metadata and border command types, JSON/legacy form decoding, and validation | Routers pass validated values to services; this module has no Flask imports. |
| [services/job_queue.py](services/job_queue.py), [services/job_store.py](services/job_store.py), [services/job_workers.py](services/job_workers.py) | Executor/future transitions, atomic JSON persistence, and background image processing | Each module owns one part of the asynchronous job lifecycle. |
| [services/preview_source_store.py](services/preview_source_store.py), [services/preview_analysis.py](services/preview_analysis.py), [services/previews.py](services/previews.py) | Private source ownership, leases and expiry; cached analysis; shared preview scheduling/rendering | Routes translate service outcomes to HTTP, including busy and missing-source responses. |
| [services/job_submission.py](services/job_submission.py), [services/job_artifacts.py](services/job_artifacts.py), [services/job_results.py](services/job_results.py) | Admission and rollback, job-owned file operations, and status/download resolution | The router handles HTTP status and file serving. |
| [services/location.py](services/location.py), [services/palette_exports.py](services/palette_exports.py), [services/qr_generation.py](services/qr_generation.py) | Cached address lookup, synchronous palette export, and QR orchestration | Existing image and QR processors remain reusable implementation modules. |

## C4 architecture views

The system context and container views show the current runtime. The component view zooms into the queued export path. Arrows describe calls or data access from their source. [C4 diagram guide](https://c4model.com/diagrams)

### Level 1 system context

```mermaid
flowchart LR
    person(["Person<br/>Photographer or designer"])
    toolkit["Software system<br/>Image Processing Toolkit"]
    geo["External software system<br/>Nominatim geocoder"]
    person -->|"Previews images and downloads exports"| toolkit
    toolkit -->|"Resolves a supplied address to coordinates"| geo
```

Both committed address lookup and address-only metadata export can call Nominatim. QR generation encodes the supplied destination URL locally.

### Level 2 containers and storage

```mermaid
flowchart LR
    person(["Person<br/>Toolkit user"])
    geo["External system<br/>Nominatim"]
    subgraph toolkit["Image Processing Toolkit"]
        ui["Browser application<br/>React and TypeScript"]
        api["Web application<br/>Flask and Gunicorn"]
        jobs[("Job records<br/>JSON files")]
        artifacts[("Job artifacts<br/>Originals, outputs, previews")]
        temporary[("Private preview storage<br/>Manifests, originals, displays")]
        ui -->|"Loads UI, submits requests and fetches results over HTTP"| api
        api -->|"Creates and updates status"| jobs
        api -->|"Writes and serves job files"| artifacts
        api -->|"Stages, reads and expires sources"| temporary
    end
    person -->|"Edits and generates in"| ui
    api -->|"Looks up addresses over HTTPS"| geo
```

Flask serves the built SPA. Vite supplies the development server and proxy. Production runs one Gunicorn worker with four request threads. The export executor, preview slots, leases, and analysis cache live in that worker. Job records default to `data/jobs`, artifacts to `static/uploads/jobs`, and staged previews to a separate temporary root. The first two use separate production volumes. [Dockerfile](Dockerfile) · [Production Compose](docker-compose.prod.yml) · [Run guide](run-config.md)

### Level 3 components involved in a queued export

```mermaid
flowchart TB
    ui["Browser application · React"]
    subgraph api["Web application · Flask / Python"]
        router["Jobs router and presenter<br/>Parse requests and format HTTP results"]
        submit["Job submission service<br/>Admit an ordered batch"]
        staged["Preview source store and analysis cache<br/>Lease originals and reuse analysis"]
        files["Job artifact service<br/>Prepare and discard job-owned inputs"]
        queue["Job queue<br/>Dispatch work and finalize status"]
        workers["Export workers and renderers<br/>Process images and create previews"]
        store["Job store<br/>Read and atomically update JSON"]
        router -->|"Passes validated command and uploads"| submit
        submit -->|"Leases sources and reads cached values"| staged
        submit -->|"Saves uploads or copies staged originals"| files
        submit -->|"Creates job record"| store
        submit -->|"Submits job-owned inputs"| queue
        queue -->|"Runs work on executor threads"| workers
        queue -->|"Records progress and completion"| store
    end
    ui -->|"POST metadata or border over HTTP"| router
    staged -->|"Reads private originals"| temp[("Private preview storage")]
    files -->|"Writes inputs"| disk[("Job artifacts")]
    workers -->|"Reads inputs and writes outputs"| disk
    store -->|"Reads and replaces records"| json[("Job records")]
```

Consider a batch containing one staged photo and one new upload. The router decodes the manifest into an ordered command. The service leases the staged source for the current workspace, creates the job, and saves both inputs under the job ID. It hands paths and processing settings to the queue, then releases the lease. The router returns HTTP 202 with a status URL. If the user immediately removes the staged photo, the worker can still finish from its job-owned copy. A transfer failure before submission releases the lease and removes the partial job and its directory.

## Implemented code ownership

The existing top-level Python layout is retained, with `routers/` and `models/` packages for HTTP and exchanged data. These modules now own the listed responsibilities.

| Location | Responsibility and interface |
| --- | --- |
| `app.py`, `application.py`, `runtime.py` | `app.py` exports the WSGI app and dispatches the CLI. `application.create_app(...)` loads settings, constructs one runtime per app, and registers blueprints. `runtime.py` wires collaborators and owns startup/shutdown behavior. The entry point passes the execution role explicitly so moving a function cannot change behavior through `__name__`. |
| `routers/{pages,jobs,previews,location,palette,qr}.py` | Blueprints read Flask requests, call services, and translate results or known errors into HTTP. `routers/workspace.py` reads or creates the session's preview workspace ID; `routers/presenters.py` constructs response URLs and job payloads. Form decoding lives in `models/commands.py`. Routers use Flask's file-serving helpers. |
| `models/commands.py`, `models/jobs.py` | Metadata and border command types, legacy/JSON payload validation, and `TypedDict` descriptions for persisted jobs and outputs. Preserve keys and extra fields on read, update, and response serialization. Render-specific types such as `MetadataRenderOptions` stay with their existing owner. |
| `services/job_submission.py`, `services/job_results.py` | Submission accepts validated commands, upload streams, and workspace identity. It owns leasing, copying, admission, and rollback. Results resolves job status, artifact availability, and ZIP contents. It returns records, paths, or buffers to the router. |
| `services/job_store.py`, `services/job_queue.py`, `services/job_workers.py`, `services/job_artifacts.py`, `services/job_uploads.py` | The concrete store owns locking and atomic JSON replacement. The queue owns futures and conditional status transitions. Workers call existing processors. Artifact and upload modules own job directories, input copies, and cleanup. |
| `services/previews.py`, `services/location.py` | The preview service coordinates the existing store, cache, shared cold-compute slot, and independent metadata-render slot. Location owns normalized, cached committed-address lookup. The export worker retains its address fallback. |
| `services/palette_exports.py`, `services/qr_generation.py`, `services/qr_code_service.py` | Palette export synchronously writes a job and PNG. QR orchestration returns encoded image data inline. Both can consume staged palette analysis. Palette preview, staged QR, and metadata preview share the same cache and cold-compute policy. |

The factory passes each blueprint the services it uses. Services accept plain values, streams, and models. Only routers use Flask request context. The queue receives job-owned paths and processing values that survive the request. Models depend only on data types. The app fixture gives tests access to the same collaborators as a real request.

### Router inventory

| Owner | Current public method and path |
| --- | --- |
| Pages | GET `/`, `/metadata`, `/border`, `/qr-code`, `/results`, `/results/<job_id>`, `/healthz`. Register GET `/__test__/preview-metrics` only when `TOOLKIT_TEST_METRICS=1`. |
| Jobs | POST `/process-image`, `/process-images`, `/white-border`. GET `/api/jobs/<job_id>`, `/static/uploads/jobs/<job_id>/<path:filename>`, `/download/<job_id>/<filename>`, `/download-all/<job_id>`. |
| Previews | POST `/api/preview-sources`, GET `/api/preview-sources/<source_id>/display`, DELETE `/api/preview-sources/<source_id>`. POST `/api/previews/metadata` and `/api/previews/palette`. |
| Location | POST `/api/location/resolve`. |
| Palette | GET and POST `/palette`, POST `/api/palette`. GET serves the SPA. The legacy POST renders HTML validation errors or redirects to saved results. |
| QR | POST `/api/qr-code`. |

Keep Flask's built-in `static` endpoint and resolve repository `static/` and `templates/` explicitly in the factory. For each blueprint cutover, update its `url_for` callers, including the Jinja templates. The SPA client and Vite proxy already know the public paths. [Frontend API client](frontend/src/lib/toolkitApi.ts) · [Vite config](frontend/vite.config.ts) · [Palette validation template](templates/palette_validation.html)

## Migration execution record

The work packages below guided the extraction and integration. All packages and their handoff criteria are complete; the legacy request-payload and queue re-export shims have been retired.

| Work package | Owned work | Evidence required for handoff |
| --- | --- | --- |
| **A · Contract baseline** | Characterization checks and disposable storage. | Public route and response behavior is covered by API, preview, palette, QR, and browser checks. Tests create app instances with isolated storage roots. |
| **B · Factory, lifecycle, and pages** | Factory, runtime, entry point, pages router, and workspace helper. | Independent app instances, serving-process recovery, optional metrics route, runtime cleanup, CLI/browser startup, WSGI import, and Gunicorn worker shutdown are represented in code and verification. |
| **C · Job admission and results** | Jobs router/presenter, commands, records, repository, workers, and artifact services. | Mixed ordering, duplicate validation, rollback, staged-source expiry after admission, polling, historical outputs, and download behavior are covered. |
| **D · Previews and location** | Preview/location routers and services. | Session ownership, limits, bounded compute slots, cache reuse, busy/missing-source responses, response headers, and no-job preview behavior are covered. |
| **E · Palette and QR** | Palette/QR routers, export service, and generation orchestration. | Legacy form, API, direct/staged inputs, palette preview parity, QR bytes, reference limits, and no-job QR behavior are covered. |
| **F · Integration and retirement** | Blueprint registration, endpoint names, test fixtures, benchmark/browser patch targets, and import cleanup. | `app.py` has no routes; service behavior is independent of Flask request globals; job JSON and filesystem formats are unchanged; old request-payload and queue re-export shims are gone. |

The distinction between preview and final export remains part of the implemented service contract. A cold palette preview or staged QR request may yield 429 when the compute slot is busy. A final palette export computes synchronously. Metadata admission can pass a warm palette to its worker, and the worker handles a cold fit after admission.

The migration preserved existing JSON records and generated artifacts; no record migration is required.

## Verification

Use the project's Python environment with both requirements files installed. Run checks with disposable roots set before interpreter startup. The app factory also accepts explicit roots, which the tests use to isolate app instances.

```sh
(
  test_root="$(mktemp -d)"
  export TOOLKIT_JOB_STORE="$test_root/jobs"
  export TOOLKIT_UPLOAD_ROOT="$test_root/uploads/jobs"
  export TOOLKIT_PREVIEW_ROOT="$test_root/preview-sources"
  python -m unittest discover -s tests -p 'test_*.py' -v
)
```

The browser harness launches its own disposable backend. Latest frontend verification used the locally available Node 25 and Vite directly because pnpm was unavailable; TypeScript and the production build passed. Vite reports the existing large `three.module` chunk warning.

```sh
pnpm --dir frontend build
env -u TOOLKIT_BASE_URL PYTHON="$(command -v python)" node tests/qr_code_browser.cjs
```

### Integration checks

Latest verification: **93 Python tests passed**; the browser harness passed preview race/expiry, border geometry, metadata and QR typing, palette drag, staged-reference, saved-result, and narrow-screen flows. TypeScript and Vite production builds passed. `git diff --check` passed.

- **Saved results.** Follow the returned preview, image, download and status URLs. An old output without `preview_filename` falls back to `output_filename`. A missing job returns 404 for status and redirects home for downloads. A succeeded job with outputs whose directory has expired returns 410 for status and downloads. An empty ZIP request redirects to the result page. [Processing API tests](tests/test_processing_api.py)
- **Preview and export parity.** Exercise the existing rollback, expiry-during-export, cold-admission and cached-render tests. Compare cache-fit counts and image outputs on the same synthetic fixture before and after extraction. The benchmark and browser harness both depend on internal patch targets. [Preview tests](tests/test_preview_source_store.py) · [Benchmark](tests/live_preview_baseline.py) · [Recorded baseline](LIVE_PREVIEW_BASELINE.md)
- **Lifecycle.** A factory test seeds a disposable store with a queued record and confirms serving startup marks it failed while preserving the JSON record. Runtime shutdown stops the sweeper and executor. Gunicorn hook tests confirm worker exit closes the runtime without clearing artifacts, master re-exec skips cleanup, and normal master exit clears generated job directories. The browser harness starts the CLI app with disposable roots, and a separate smoke check imports `app:app` and fetches `/healthz`. [CLI entry point](app.py) · [Gunicorn hook](gunicorn.conf.py)
