from services.job_uploads import clear_job_uploads, upload_root


def on_exit(server):
    # The master owns shutdown. Recycling an individual worker keeps saved jobs.
    if not server.reexec_pid:
        clear_job_uploads(upload_root())
