"""Job status and generated artifact lookups."""

from io import BytesIO
from pathlib import Path
from typing import Any
import zipfile

from services.job_queue import JobQueue
from services.job_store import JobStore


class JobNotFound(Exception):
    pass


class JobArtifactsExpired(Exception):
    pass


class JobResultsService:
    def __init__(self, job_store: JobStore, job_queue: JobQueue, upload_root: Path):
        self.job_store = job_store
        self.job_queue = job_queue
        self.upload_root = upload_root

    def status(self, job_id: str) -> dict[str, Any]:
        job = self.job_queue.refresh_job(job_id)
        if job is None:
            raise JobNotFound(job_id)
        self._require_artifacts(job)
        return job

    def for_download(self, job_id: str) -> dict[str, Any] | None:
        job = self.job_store.load_job(job_id)
        if job is None:
            return None
        self._require_artifacts(job)
        return job

    def archive(self, job_id: str, job: dict[str, Any]) -> BytesIO:
        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in job.get("outputs", []):
                filename = item["output_filename"]
                path = self.upload_root / job_id / filename
                if path.exists():
                    archive.write(path, arcname=filename)
        output.seek(0)
        return output

    def artifacts_expired(self, job: dict[str, Any]) -> bool:
        return (
            job.get("status") == "succeeded"
            and bool(job.get("outputs"))
            and not (self.upload_root / job["id"]).is_dir()
        )

    def _require_artifacts(self, job: dict[str, Any]) -> None:
        if self.artifacts_expired(job):
            raise JobArtifactsExpired(job["id"])
