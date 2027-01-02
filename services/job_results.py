"""Job status and generated artifact lookups."""

from pathlib import Path
import re
import shutil
import stat
import tempfile
from typing import Any, BinaryIO
import zipfile

from services.job_queue import JobQueue
from services.job_store import JobStore


_JOB_ID_PATTERN = re.compile(r"[0-9a-f]{32}\Z")
DEFAULT_ARCHIVE_SPOOL_THRESHOLD = 8 * 1024 * 1024


class JobNotFound(Exception):
    pass


class JobArtifactsExpired(Exception):
    pass


class JobResultsService:
    def __init__(
        self,
        job_store: JobStore,
        job_queue: JobQueue,
        upload_root: Path,
        *,
        archive_spool_threshold: int = DEFAULT_ARCHIVE_SPOOL_THRESHOLD,
    ):
        if type(archive_spool_threshold) is not int or archive_spool_threshold < 1:
            raise ValueError("archive_spool_threshold must be a positive integer")
        self.job_store = job_store
        self.job_queue = job_queue
        self.upload_root = upload_root
        self.archive_spool_threshold = archive_spool_threshold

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

    def archive(self, job_id: str, job: dict[str, Any]) -> BinaryIO:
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
            try:
                path = self._checked_file(job_id, filename)
            except FileNotFoundError as exc:
                raise JobArtifactsExpired(job_id) from exc
            seen.add(filename)
            resolved_members.append((path, filename))

        output = tempfile.SpooledTemporaryFile(
            max_size=self.archive_spool_threshold,
            mode="w+b",
        )
        try:
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path, filename in resolved_members:
                    try:
                        info = zipfile.ZipInfo.from_file(path, arcname=filename)
                        source = path.open("rb")
                    except FileNotFoundError as exc:
                        raise JobArtifactsExpired(job_id) from exc
                    info.compress_type = archive.compression
                    with source, archive.open(info, "w") as member:
                        shutil.copyfileobj(source, member, length=64 * 1024)
            output.seek(0)
            return output
        except BaseException:
            output.close()
            raise

    def resolve_preview(
        self,
        job: dict[str, Any],
        output: dict[str, Any],
    ) -> tuple[str, Path]:
        """Return the checked preview member, or its checked output fallback."""
        job_id = job.get("id")
        outputs = job.get("outputs", [])
        if (
            not self._canonical_job_id(job_id)
            or job.get("status") != "succeeded"
            or not isinstance(outputs, list)
            or not isinstance(output, dict)
            or output not in outputs
        ):
            raise JobArtifactsExpired(job_id)

        output_filename = output.get("output_filename")
        if not self._canonical_basename(output_filename):
            raise JobArtifactsExpired(job_id)
        try:
            output_path = self._checked_file(job_id, output_filename)
        except (FileNotFoundError, JobArtifactsExpired) as exc:
            raise JobArtifactsExpired(job_id) from exc

        preview_filename = output.get("preview_filename")
        if not self._canonical_basename(preview_filename):
            return output_filename, output_path
        if preview_filename == output_filename:
            return output_filename, output_path
        try:
            return preview_filename, self._checked_file(job_id, preview_filename)
        except FileNotFoundError:
            return output_filename, output_path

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

        declared_output: dict[str, Any] | None = None
        declared_preview: dict[str, Any] | None = None
        for item in outputs:
            if not isinstance(item, dict):
                continue
            output_filename = item.get("output_filename")
            if self._canonical_basename(output_filename) and output_filename == filename:
                declared_output = item
                break
            preview_filename = item.get("preview_filename")
            if (
                role == "inline"
                and self._canonical_basename(preview_filename)
                and preview_filename == filename
            ):
                declared_preview = item
                break

        if declared_output is None and declared_preview is None:
            return None

        try:
            if declared_preview is not None:
                return self.resolve_preview(job, declared_preview)[1]
            return self._checked_file(job_id, filename)
        except FileNotFoundError as exc:
            raise JobArtifactsExpired(job_id) from exc

    def artifacts_expired(self, job: dict[str, Any]) -> bool:
        if job.get("status") != "succeeded":
            return False
        outputs = job.get("outputs", [])
        if not outputs:
            return False
        job_id = job.get("id")
        if not self._canonical_job_id(job_id) or not isinstance(outputs, list):
            return True

        seen = set()
        for item in outputs:
            filename = item.get("output_filename") if isinstance(item, dict) else None
            if not self._canonical_basename(filename) or filename in seen:
                return True
            seen.add(filename)
            try:
                self._checked_file(job_id, filename)
            except (FileNotFoundError, JobArtifactsExpired):
                return True
        return False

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

    def _checked_file(self, job_id: str, filename: str) -> Path:
        if not self._canonical_job_id(job_id) or not self._canonical_basename(filename):
            raise JobArtifactsExpired(job_id)
        root = self.upload_root.resolve(strict=True)
        job_directory = root / job_id
        directory_info = job_directory.lstat()
        if stat.S_ISLNK(directory_info.st_mode) or not stat.S_ISDIR(directory_info.st_mode):
            raise JobArtifactsExpired(job_id)
        resolved_directory = job_directory.resolve(strict=True)
        try:
            resolved_directory.relative_to(root)
        except ValueError as exc:
            raise JobArtifactsExpired(job_id) from exc
        path = job_directory / filename
        file_info = path.lstat()
        if stat.S_ISLNK(file_info.st_mode) or not stat.S_ISREG(file_info.st_mode):
            raise JobArtifactsExpired(job_id)
        resolved_path = path.resolve(strict=True)
        if resolved_path.parent != resolved_directory:
            raise JobArtifactsExpired(job_id)
        return resolved_path
