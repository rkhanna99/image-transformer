"""In-process executor and future tracking for admitted jobs."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import logging
import os
import threading
from typing import TYPE_CHECKING, Any

from services import job_workers
from services.job_errors import job_error_message

if TYPE_CHECKING:
    from services.job_store import JobStore


logger = logging.getLogger("image_transformer.jobs")


class JobQueue:
    def __init__(self, store: JobStore, max_workers: int | None = None):
        self.store = store
        self.executor = ThreadPoolExecutor(
            max_workers=max_workers or max(2, (os.cpu_count() or 2) // 2)
        )
        self._futures: dict[str, Future] = {}
        self._lock = threading.Lock()

    def submit_metadata_job(
        self,
        job_id: str,
        upload_folder: str,
        items: list[dict[str, Any]],
    ) -> None:
        self.store.update_job(job_id, status="queued")
        future = self.executor.submit(
            job_workers.process_metadata_images,
            job_id,
            upload_folder,
            items,
        )
        self._track_future(job_id, future)

    def submit_border_job(
        self,
        job_id: str,
        upload_folder: str,
        items: list[dict[str, Any]],
        border_size: int,
        aspect_ratio: str,
    ) -> None:
        self.store.update_job(job_id, status="queued")
        future = self.executor.submit(
            job_workers.process_border_images,
            job_id,
            upload_folder,
            items,
            border_size,
            aspect_ratio,
        )
        self._track_future(job_id, future)

    def refresh_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.store.load_job(job_id)
        if job is None:
            return None
        with self._lock:
            future = self._futures.get(job_id)
        if future and future.running() and job["status"] == "queued":
            logger.info("Running job_id=%s", job_id)
            job = self.store.update_job(
                job_id,
                _expected_statuses={"queued"},
                status="running",
            ) or job
        return job

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = False) -> None:
        self.executor.shutdown(wait=wait, cancel_futures=cancel_futures)

    def _track_future(self, job_id: str, future: Future) -> None:
        logger.info("Queued job_id=%s", job_id)
        with self._lock:
            self._futures[job_id] = future
        future.add_done_callback(lambda done_future: self._finalize_job(job_id, done_future))

    def _finalize_job(self, job_id: str, future: Future) -> None:
        try:
            result = future.result()
            self.store.update_job(
                job_id,
                status="succeeded",
                outputs=result["outputs"],
                error=None,
            )
            logger.info("Succeeded job_id=%s outputs=%s", job_id, len(result["outputs"]))
        except Exception as exc:
            self.store.update_job(
                job_id,
                status="failed",
                error=job_error_message(exc),
            )
            logger.error(
                "Job failed event=job_failed job_id=%s error_class=%s",
                job_id,
                type(exc).__name__,
            )
        finally:
            with self._lock:
                self._futures.pop(job_id, None)
