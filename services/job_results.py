"""Job status and generated artifact lookups."""

from io import BytesIO
from pathlib import Path
import re
from typing import Any
import zipfile

from services.job_queue import JobQueue
from services.job_store import JobStore


_JOB_ID_PATTERN = re.compile(r"[0-9a-f]{32}\Z")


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
        if not self._canonical_job_id(job_id):
            raise JobNotFound(job_id)
        job = self.job_queue.refresh_job(job_id)
        if job is None or job.get("id") != job_id:
            raise JobNotFound(job_id)
        self._require_artifacts(job)
        return job

    def for_download(self, job_id: str) -> dict[str, Any] | None:
        if not self._canonical_job_id(job_id):
            return None
        job = self.job_store.load_job(job_id)
        if job is None or job.get("id") != job_id:
            return None
        self._require_artifacts(job)
        return job

    def archive(self, job_id: str, job: dict[str, Any]) -> BytesIO:
        if (
            not self._canonical_job_id(job_id)
            or job.get("id") != job_id
            or job.get("status") != "succeeded"
        ):
            raise JobArtifactsExpired(job_id)

        members = job.get("outputs", [])
        if not isinstance(members, list):
            raise JobArtifactsExpired(job_id)
        resolved_members = []
        seen = set()
        for item in members:
            filename = item.get("output_filename") if isinstance(item, dict) else None
            if not self._canonical_basename(filename) or filename in seen:
                raise JobArtifactsExpired(job_id)
            path = self._checked_file(job_id, filename)
            if path is None:
                raise JobArtifactsExpired(job_id)
            seen.add(filename)
            resolved_members.append((path, filename))

        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, filename in resolved_members:
                archive.write(path, arcname=filename)
        output.seek(0)
        return output

    def artifact_path(self, job: dict[str, Any], filename: str, *, role: str) -> Path | None:
        """Resolve one successful, exactly declared result member from a loaded manifest."""
        job_id = job.get("id")
        if (
            role not in {"output", "inline"}
            or not self._canonical_job_id(job_id)
            or not self._canonical_basename(filename)
            or job.get("status") != "succeeded"
        ):
            return None
        outputs = job.get("outputs", [])
        if not isinstance(outputs, list):
            return None

        declared = False
        for item in outputs:
            if not isinstance(item, dict):
                continue
            output_filename = item.get("output_filename")
            if role == "output":
                members = (output_filename,)
            else:
                preview_filename = item.get("preview_filename")
                if not self._canonical_basename(preview_filename):
                    preview_filename = output_filename
                members = (output_filename, preview_filename)
            if any(self._canonical_basename(member) and member == filename for member in members):
                declared = True
                break

        if not declared:
            return None
        path = self._checked_file(job_id, filename)
        if path is None:
            raise JobArtifactsExpired(job_id)
        return path

    def artifacts_expired(self, job: dict[str, Any]) -> bool:
        return (
            job.get("status") == "succeeded"
            and bool(job.get("outputs"))
            and not (self.upload_root / job.get("id", "")).is_dir()
        )

    def _require_artifacts(self, job: dict[str, Any]) -> None:
        if self.artifacts_expired(job):
            raise JobArtifactsExpired(job["id"])

    @staticmethod
    def _canonical_job_id(job_id: object) -> bool:
        return isinstance(job_id, str) and _JOB_ID_PATTERN.fullmatch(job_id) is not None

    @staticmethod
    def _canonical_basename(filename: object) -> bool:
        return (
            isinstance(filename, str)
            and bool(filename)
            and filename not in {".", ".."}
            and "\x00" not in filename
            and "/" not in filename
            and "\\" not in filename
        )

    def _checked_file(self, job_id: str, filename: str) -> Path | None:
        if not self._canonical_job_id(job_id) or not self._canonical_basename(filename):
            return None
        root = self.upload_root.resolve()
        job_directory = root / job_id
        if job_directory.is_symlink() or not job_directory.is_dir():
            return None
        try:
            resolved_directory = job_directory.resolve(strict=True)
            resolved_directory.relative_to(root)
            path = job_directory / filename
            if path.is_symlink() or not path.is_file():
                return None
            resolved_path = path.resolve(strict=True)
            if resolved_path.parent != resolved_directory:
                return None
            return resolved_path
        except (OSError, RuntimeError, ValueError):
            return None
