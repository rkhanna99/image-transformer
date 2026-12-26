# Run and Deployment Guide

## Local development

Use Python 3.11 for Flask and Node 22 with pnpm 10.34.3 for the React client.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints-runtime.txt -r requirements.txt gunicorn
python -m pip check
DEV=0 TOOLKIT_RELOAD=1 python app.py
```

In a second terminal:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev --host 127.0.0.1
```

Open `http://127.0.0.1:5173`. Vite proxies to `TOOLKIT_BACKEND_URL`, defaulting to `http://127.0.0.1:5000`. If Flask runs in the development Compose service, set `TOOLKIT_BACKEND_URL=http://127.0.0.1:55000`. Flask uses `DEV=0`. Vite provides frontend reloads without adding Flask's live-reload script to the SPA.

Vite 8.0.5 is affected by [GHSA-p4f5-76q4-ffq7](https://github.com/advisories/GHSA-p4f5-76q4-ffq7) when exposed to the network. Keep it bound to `127.0.0.1` and do not publish its port. The frontend maintainer owns upgrading and retesting the locked toolchain.

For backend-only Docker development, `docker compose up --build` exposes Flask at `http://localhost:55000`. Run Vite on the host to work on the UI. The development service enables `TOOLKIT_RELOAD=1` for Python source reloads without the livereload script or debugger. Apply Compose configuration changes with `docker compose up -d`. If `TOOLKIT_RELOAD` is disabled, restart Flask after backend edits; Vite reloads frontend code only. Production does not enable Python reload.

## Runtime dependency resolution

`requirements.txt` includes `constraints-runtime.txt`. This constraint file pins the Python 3.11 Flask/Gunicorn runtime and its transitive packages. Keep Gunicorn in local and container installs. OpenCV stays in `requirements-test.txt` and is installed only for test runs. Install it with the same constraints.

```sh
python -m pip install -c constraints-runtime.txt -r requirements-test.txt
python -m pip check
```

To refresh the lock, resolve `requirements.txt` and Gunicorn in a clean Python 3.11 environment from a temporary copy with its first `-c constraints-runtime.txt` line removed. Review the resolver output and `python -m pip freeze --all`, then update the exact package pins in `constraints-runtime.txt` and omit pip itself. Install the refreshed set in another clean environment with the constraints and run `pip check`. Install test requirements with the same constraints and run `pip check` again. Keep OpenCV out of the runtime constraints.

On 2026-12-26, one of the 34 pinned runtime packages had a published advisory. Pillow 13.0.0 includes the PSD decoder fix in [GHSA-cfh3-3jmp-rvhc](https://github.com/advisories/GHSA-cfh3-3jmp-rvhc), but remains affected by [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). No patched Pillow release was available. The advisory requires an ImageMath integer divide or modulo on a crafted mode-`I` image. The application does not call `PIL.ImageMath`. The backend dependency maintainer owns checking for a fix and revalidating palette samples when one ships. The Certifi, IDNA, Requests, urllib3 and Tornado pins address prior findings. Geopy uses Requests for its Nominatim adapter, so the Requests fixes cover that outbound path.

## Production

The production Docker build compiles the UI with Node 22, copies the bundle into the Python runtime, and runs Gunicorn with one worker and four threads. One worker/replica is required by the current in-process job queue.

Run production independently from the development Compose file:

```sh
docker compose -f docker-compose.prod.yml up --build -d
```

Production Compose mounts separate volumes at `/app/data/jobs` and `/app/static/uploads`. Gunicorn loads `gunicorn.conf.py` and clears generated job directories when the master exits. JSON job records persist. Download artifacts before stopping the service. Check health with `docker compose -f docker-compose.prod.yml ps` and logs with `docker compose -f docker-compose.prod.yml logs -f`.

For isolated development and tests, set `TOOLKIT_JOB_STORE` and `TOOLKIT_UPLOAD_ROOT` to separate writable directories. The defaults are `data/jobs` and `static/uploads/jobs` under the project root. The Flask test modules use temporary directories for both paths before importing the app.

For non-Compose deployments, mount persistent storage at those same two paths and run exactly one application replica. Set `SECRET_KEY` through the deployment environment when Flask sessions are used. Do not mount the repository root over `/app` in production.
