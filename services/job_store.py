"""Atomic filesystem repository for job records."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import threading
from typing import Any
from uuid import uuid4

from models.jobs import JobRecord


logger = logging.getLogger("image_transformer.jobs")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def job_path(self, job_id: str) -> Path:
        return self.root / f"{job_id}.json"

    def create_job(self, job_type: str, source: str, total_items: int) -> JobRecord:
        now = utc_now_iso()
        job: JobRecord = {
            "id": uuid4().hex,
            "type": job_type,
            "source": source,
            "status": "queued",
            "total_items": total_items,
            "created_at": now,
            "updated_at": now,
            "outputs": [],
            "error": None,
        }
        self.save_job(job)
        logger.info(
            "Created job_id=%s type=%s source=%s total_items=%s",
            job["id"],
            job_type,
            source,
            total_items,
        )
        return job

    def save_job(self, job: dict[str, Any]) -> None:
        path = self.job_path(job["id"])
        payload = dict(job)
        payload["updated_at"] = utc_now_iso()
        with self._lock:
            temporary_path = path.with_suffix(".json.tmp")
            temporary_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            temporary_path.replace(path)

    def load_job(self, job_id: str) -> JobRecord | None:
        path = self.job_path(job_id)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def delete_job(self, job_id: str) -> None:
        with self._lock:
            self.job_path(job_id).unlink(missing_ok=True)

    def update_job(
        self,
        job_id: str,
        _expected_statuses: set[str] | None = None,
        **changes: Any,
    ) -> JobRecord | None:
        with self._lock:
            job = self.load_job(job_id)
            if job is None:
                return None
            if _expected_statuses is not None and job.get("status") not in _expected_statuses:
                return job
            job.update(changes)
            self.save_job(job)
            return job

    def mark_incomplete_jobs_failed(self) -> None:
        with self._lock:
            for path in self.root.glob("*.json"):
                job = json.loads(path.read_text(encoding="utf-8"))
                if job.get("status") in {"queued", "running"}:
                    job["status"] = "failed"
                    job["error"] = "Job interrupted by application restart"
                    self.save_job(job)
