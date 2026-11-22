from services.job_uploads import clear_job_uploads, upload_root


def on_exit(server):
    # The master owns shutdown. Recycling an individual worker keeps saved jobs.
    if not server.reexec_pid:
        clear_job_uploads(upload_root())


def worker_exit(server, worker):
    """Release worker-local threads while preserving completed job files."""
    flask_app = getattr(worker, "wsgi", None)
    extensions = getattr(flask_app, "extensions", {})
    runtime = extensions.get("image_transformer")
    if runtime is not None:
        runtime.close(clear_artifacts=False, wait=False)
