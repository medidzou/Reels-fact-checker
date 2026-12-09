"""In-memory jobs: the API answers at once and the client polls until the transcript is ready."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import time
from typing import Any, Optional
import uuid

from app.errors import UserError

logger = logging.getLogger(__name__)

INTERNAL_ERROR = "Erreur inattendue pendant le traitement. Réessaie dans un moment."

Work = Callable[[Callable[[str], None]], Awaitable[dict[str, Any]]]


@dataclass
class Job:
    id: str
    status: str = "queued"  # queued | running | done | error
    stage: str = "queued"  # queued | fetching | transcribing | done | error
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "status": self.status, "stage": self.stage, "result": self.result, "error": self.error}


class JobStore:
    def __init__(self, ttl_seconds: int = 3600) -> None:
        self.ttl = ttl_seconds
        self._jobs: dict[str, Job] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def submit(self, work: Work) -> Job:
        self.prune()
        job = Job(id=uuid.uuid4().hex)
        self._jobs[job.id] = job
        task = asyncio.create_task(self._run(job, work))
        self._tasks[job.id] = task
        task.add_done_callback(lambda _t, jid=job.id: self._tasks.pop(jid, None))
        return job

    async def wait(self, job_id: str) -> Optional[Job]:
        task = self._tasks.get(job_id)
        if task:
            await asyncio.shield(task)
        return self._jobs.get(job_id)

    async def _run(self, job: Job, work: Work) -> None:
        def on_stage(stage: str) -> None:
            job.status = "running"
            job.stage = stage

        try:
            job.result = await work(on_stage)
            job.status = job.stage = "done"
        except UserError as exc:
            job.error = str(exc)
            job.status = job.stage = "error"
        except Exception:  # noqa: BLE001 - never leak internals to the client
            logger.exception("Job %s failed", job.id)
            job.error = INTERNAL_ERROR
            job.status = job.stage = "error"

    def prune(self) -> None:
        cutoff = time.time() - self.ttl
        for job_id in [jid for jid, job in self._jobs.items() if job.created_at < cutoff and jid not in self._tasks]:
            del self._jobs[job_id]
