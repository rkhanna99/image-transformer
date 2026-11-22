"""WSGI entry point and local development launcher."""

import os
import signal

from application import create_app, run_server
from runtime import ApplicationRuntime

DEV_MODE = os.getenv("DEV", os.getenv("FLASK_ENV", "")).lower() in {
    "1",
    "true",
    "dev",
    "development",
}
PYTHON_RELOAD = not DEV_MODE and os.getenv("TOOLKIT_RELOAD", "0").lower() in {
    "1",
    "true",
}
SERVES_REQUESTS = not (
    __name__ == "__main__"
    and PYTHON_RELOAD
    and os.getenv("WERKZEUG_RUN_MAIN") != "true"
)

app = create_app(serves_requests=SERVES_REQUESTS)
runtime: ApplicationRuntime = app.extensions["image_transformer"]


if __name__ == "__main__":
    def stop_server(_signal, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop_server)
    try:
        run_server(app)
    except SystemExit as exc:
        if exc.code not in (None, 0):
            raise
    except KeyboardInterrupt:
        pass
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        runtime.close(clear_artifacts=True, wait=True)
