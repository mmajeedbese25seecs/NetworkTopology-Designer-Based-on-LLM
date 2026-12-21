"""In-memory background jobs with progress for heavy analysis tasks."""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable

_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def create_job(kind: str) -> str:
    jid = uuid.uuid4().hex[:12]
    with _lock:
        _jobs[jid] = {
            "id": jid,
            "kind": kind,
            "status": "queued",
            "progress": 0,
            "message": "Queued",
            "result": None,
            "error": None,
            "created_at": time.time(),
        }
    return jid


def get_job(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def update_job(job_id: str, **fields: Any) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job.update(fields)


def set_progress(job_id: str, progress: int, message: str = "") -> None:
    update_job(job_id, progress=max(0, min(100, int(progress))),
               message=message or None, status="running")


def run_in_background(kind: str, fn: Callable[[Callable[[int, str], None]], Any]) -> str:
    """fn receives a progress(pct, message) callback and returns the result."""
    jid = create_job(kind)

    def progress(pct: int, message: str = "") -> None:
        set_progress(jid, pct, message)

    def worker() -> None:
        update_job(jid, status="running", progress=1, message="Starting")
        try:
            result = fn(progress)
            update_job(jid, status="done", progress=100, message="Done", result=result)
        except Exception as e:
            update_job(
                jid,
                status="error",
                progress=100,
                message=str(e) or "Failed",
                error=str(e) or "Something went wrong.",
            )

    threading.Thread(target=worker, daemon=True).start()
    return jid
