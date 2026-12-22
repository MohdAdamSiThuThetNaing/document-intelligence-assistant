"""Background jobs backed by PostgreSQL.

The API enqueues work (document ingestion, report generation) and returns at once. A worker
claims queued jobs with `FOR UPDATE SKIP LOCKED`, so several workers never take the same job,
and reports progress, which the UI polls.

- Progress and logs: every stage updates `progress`/`stage` and writes a row to `job_events`.
- Cancel: a queued job is cancelled at once; a running job stops at its next progress check.
  Ingestion saves everything in one transaction at the end, so a cancelled job leaves nothing
  half-written.
- Retry: temporary errors (model overloaded, network) are retried automatically with
  exponential backoff up to `job_max_attempts`. Permanent errors (unreadable file, duplicate)
  fail at once. Failed or cancelled jobs can be retried by hand.
- Recovery: while a job runs, a heartbeat is written every few seconds. A running job without a
  heartbeat for `job_stale_seconds` (the server was stopped or crashed) is put back in the
  queue, or marked failed if it has no attempts left.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable

from psycopg.types.json import Jsonb

from app.config import get_settings
from app.db import connection

log = logging.getLogger("jobs")

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"
ACTIVE = ("queued", "running")
# Columns returned to clients (never the uploaded bytes).
PUBLIC = (
    "id, kind, label, status, progress, stage, payload, result, error, attempts, max_attempts, "
    "cancel_requested, run_after, created_at, started_at, finished_at"
)


class JobCancelled(Exception):
    """Raised inside a running job when a user asked to cancel it."""


class PermanentError(Exception):
    """A failure that retrying cannot fix (bad file, duplicate, nothing to report on)."""


class JobStateError(Exception):
    """The job is not in a state that allows the requested action."""


# --------------------------------------------------------------------------- queue operations


def enqueue(kind: str, workspace_id: str, user_id: str | None, label: str,
            payload: dict | None = None, data: bytes | None = None) -> dict:
    job_id = str(uuid.uuid4())
    with connection() as conn:
        conn.execute(
            "INSERT INTO jobs (id, workspace_id, created_by, kind, label, payload, input, max_attempts) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (job_id, workspace_id, user_id, kind, label, Jsonb(payload or {}), data, get_settings().job_max_attempts),
        )
    add_event(job_id, "Queued.")
    return get_job(job_id, workspace_id)


def add_event(job_id: str, message: str, level: str = "info") -> None:
    with connection() as conn:
        conn.execute("INSERT INTO job_events (job_id, level, message) VALUES (%s,%s,%s)", (job_id, level, message))
    getattr(log, "warning" if level == "warning" else level)("job %s: %s", job_id, message)


def _public(row: dict) -> dict:
    row["id"] = str(row["id"])
    return row


def get_job(job_id: str, workspace_id: str, with_events: bool = True) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            f"SELECT {PUBLIC} FROM jobs WHERE id = %s AND workspace_id = %s", (job_id, workspace_id)
        ).fetchone()
        if row is None:
            return None
        if with_events:
            row["events"] = conn.execute(
                "SELECT level, message, created_at FROM job_events WHERE job_id = %s ORDER BY id", (job_id,)
            ).fetchall()
    return _public(row)


def list_jobs(workspace_id: str, limit: int = 30) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            f"SELECT {PUBLIC} FROM jobs WHERE workspace_id = %s ORDER BY created_at DESC LIMIT %s",
            (workspace_id, limit),
        ).fetchall()
    return [_public(r) for r in rows]


def active_ingest_with_hash(workspace_id: str, file_hash: str) -> str | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT id FROM jobs WHERE workspace_id = %s AND kind = 'ingest' AND status IN ('queued','running') "
            "AND payload->>'file_hash' = %s LIMIT 1",
            (workspace_id, file_hash),
        ).fetchone()
    return str(row["id"]) if row else None


def request_cancel(job_id: str, workspace_id: str) -> dict:
    with connection() as conn:
        row = conn.execute(
            "SELECT status FROM jobs WHERE id = %s AND workspace_id = %s FOR UPDATE", (job_id, workspace_id)
        ).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["status"] == "queued":
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = now(), stage = 'Cancelled' WHERE id = %s", (job_id,)
            )
            message = "Cancelled before it started."
        elif row["status"] == "running":
            conn.execute("UPDATE jobs SET cancel_requested = true WHERE id = %s", (job_id,))
            message = "Cancel requested; stopping at the next step."
        else:
            raise JobStateError(f"A {row['status']} job cannot be cancelled.")
    add_event(job_id, message, "warning")
    return get_job(job_id, workspace_id)


def retry(job_id: str, workspace_id: str) -> dict:
    with connection() as conn:
        row = conn.execute(
            "SELECT status, kind, input IS NOT NULL AS has_input FROM jobs WHERE id = %s AND workspace_id = %s FOR UPDATE",
            (job_id, workspace_id),
        ).fetchone()
        if row is None:
            raise KeyError(job_id)
        if row["status"] not in ("failed", "cancelled"):
            raise JobStateError(f"Only failed or cancelled jobs can be retried (this one is {row['status']}).")
        if row["kind"] == "ingest" and not row["has_input"]:
            raise JobStateError("The uploaded file is no longer stored. Upload it again.")
        conn.execute(
            """UPDATE jobs SET status = 'queued', attempts = 0, progress = 0, stage = NULL, error = NULL,
                   result = NULL, cancel_requested = false, run_after = now(), worker = NULL,
                   started_at = NULL, finished_at = NULL
               WHERE id = %s""",
            (job_id,),
        )
    add_event(job_id, "Retry requested; queued again.")
    return get_job(job_id, workspace_id)


def claim(worker: str = WORKER_ID) -> dict | None:
    """Take the oldest job that is due. SKIP LOCKED keeps workers from taking the same job."""
    with connection() as conn:
        return conn.execute(
            """UPDATE jobs SET status = 'running', attempts = attempts + 1, worker = %s,
                   heartbeat_at = now(), started_at = coalesce(started_at, now())
               WHERE id = (SELECT id FROM jobs WHERE status = 'queued' AND run_after <= now()
                           ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING *""",
            (worker,),
        ).fetchone()


def recover_stale(stale_seconds: int | None = None) -> int:
    """Re-queue running jobs whose worker stopped reporting (crash or restart)."""
    stale = stale_seconds if stale_seconds is not None else get_settings().job_stale_seconds
    with connection() as conn:
        rows = conn.execute(
            """UPDATE jobs SET status = CASE WHEN attempts < max_attempts THEN 'queued' ELSE 'failed' END,
                   error = CASE WHEN attempts < max_attempts THEN NULL
                                ELSE 'The worker stopped while running this job and no attempts are left.' END,
                   finished_at = CASE WHEN attempts < max_attempts THEN NULL ELSE now() END,
                   worker = NULL, run_after = now()
               WHERE status = 'running' AND heartbeat_at < now() - make_interval(secs => %s)
               RETURNING id, status""",
            (stale,),
        ).fetchall()
    for row in rows:
        if row["status"] == "queued":
            add_event(str(row["id"]), "The worker stopped while running this job (server restart or crash). Queued again.", "warning")
        else:
            add_event(str(row["id"]), "The worker stopped while running this job and no attempts are left.", "error")
    return len(rows)


# --------------------------------------------------------------------------- running a job


class Progress:
    """Passed to the work functions: reports progress and stops the job if cancelled."""

    def __init__(self, job_id: str):
        self.job_id = job_id
        self.stage: str | None = None

    def __call__(self, percent: int, stage: str) -> None:
        with connection() as conn:
            row = conn.execute(
                "UPDATE jobs SET progress = %s, stage = %s, heartbeat_at = now() WHERE id = %s RETURNING cancel_requested",
                (max(0, min(99, int(percent))), stage, self.job_id),
            ).fetchone()
        if stage != self.stage:
            self.stage = stage
            add_event(self.job_id, stage)
        if row and row["cancel_requested"]:
            raise JobCancelled()


class _Heartbeat(threading.Thread):
    """Keeps heartbeat_at fresh during long single steps (e.g. one slow model call)."""

    def __init__(self, job_id: str, every: float):
        super().__init__(daemon=True)
        self.job_id, self.every, self.stopped = job_id, every, threading.Event()

    def run(self) -> None:
        while not self.stopped.wait(self.every):
            try:
                with connection() as conn:
                    conn.execute("UPDATE jobs SET heartbeat_at = now() WHERE id = %s AND status = 'running'", (self.job_id,))
            except Exception:  # noqa: BLE001 - a missed beat is not fatal
                log.exception("heartbeat failed for job %s", self.job_id)


def _run_ingest(job: dict, progress: Progress) -> dict:
    from app.ingestion.extract import ExtractionError
    from app.ingestion.pipeline import DuplicateDocument, ingest

    workspace_id = str(job["workspace_id"])
    user_id = str(job["created_by"]) if job["created_by"] else None
    replaces = job["payload"].get("replaces")
    try:
        document_id = ingest(job["payload"]["filename"], bytes(job["input"]), workspace_id, user_id, progress=progress)
    except DuplicateDocument as dup:
        raise PermanentError(f"This file is already in the workspace (document {dup.document_id}).") from None
    except ExtractionError as exc:
        raise PermanentError(str(exc)) from None
    if replaces:
        _link_replacement(workspace_id, document_id, replaces, job["payload"]["filename"])
    enqueue_analysis(workspace_id, user_id)
    return {"document_id": document_id, "replaces": replaces}


def _link_replacement(workspace_id: str, new_id: str, old_id: str, filename: str) -> None:
    """A replacement upload supersedes the old version, which stays as history."""
    with connection() as conn:
        old = conn.execute(
            "SELECT filename FROM documents WHERE id = %s AND workspace_id = %s", (old_id, workspace_id)
        ).fetchone()
        if old is None:
            return  # the old version was removed meanwhile
        conn.execute(
            "INSERT INTO document_relations (id, workspace_id, source_id, target_id, relation, quote, explanation, origin) "
            "VALUES (%s,%s,%s,%s,'supersedes',%s,%s,'user')",
            (str(uuid.uuid4()), workspace_id, new_id, old_id, f"Uploaded {filename} as a new version of {old['filename']}.",
             "Replaced by a user upload."),
        )


def _run_reindex(job: dict, progress: Progress) -> dict:
    from app.ingestion.extract import ExtractionError
    from app.ingestion.pipeline import DocumentGone, DuplicateDocument, ingest

    document_id = job["payload"]["document_id"]
    workspace_id = str(job["workspace_id"])
    with connection() as conn:
        row = conn.execute(
            "SELECT d.filename, f.data FROM documents d JOIN document_files f ON f.document_id = d.id "
            "WHERE d.id = %s AND d.workspace_id = %s",
            (document_id, workspace_id),
        ).fetchone()
    if row is None:
        raise PermanentError("The document or its original file is no longer stored. Upload it again.")
    try:
        ingest(row["filename"], bytes(row["data"]), workspace_id, progress=progress, document_id=document_id)
    except DocumentGone:
        raise PermanentError("The document was removed before it could be reindexed.") from None
    except (DuplicateDocument, ExtractionError) as exc:
        raise PermanentError(str(exc)) from None
    return {"document_id": document_id}


def reindex(workspace_id: str, user_id: str | None, document_ids: list[str] | None = None) -> dict:
    """Queue a reindex job for each document with a stored original (all documents by default)."""
    with connection() as conn:
        rows = conn.execute(
            "SELECT d.id, d.filename, f.document_id IS NOT NULL AS stored FROM documents d "
            "LEFT JOIN document_files f ON f.document_id = d.id "
            "WHERE d.workspace_id = %s AND (%s::uuid[] IS NULL OR d.id = ANY(%s::uuid[])) ORDER BY d.filename",
            (workspace_id, document_ids, document_ids),
        ).fetchall()
        busy = {r["payload"]["document_id"] for r in conn.execute(
            "SELECT payload FROM jobs WHERE workspace_id = %s AND kind = 'reindex' AND status IN ('queued','running')",
            (workspace_id,)).fetchall()}
    queued, skipped = [], []
    for r in rows:
        if not r["stored"]:
            skipped.append({"id": str(r["id"]), "filename": r["filename"],
                            "reason": "Uploaded before original files were kept. Upload it again once."})
        elif str(r["id"]) in busy:
            skipped.append({"id": str(r["id"]), "filename": r["filename"], "reason": "Already being reindexed."})
        else:
            queued.append(enqueue("reindex", workspace_id, user_id, f"Reindex {r['filename']}",
                                  {"document_id": str(r["id"]), "filename": r["filename"]}))
    if queued:
        enqueue_analysis(workspace_id, user_id, run_last=True)
    return {"queued": queued, "skipped": skipped}


def _run_report(job: dict, progress: Progress) -> dict:
    from app import reports

    try:
        report = reports.generate_report(str(job["workspace_id"]), str(job["created_by"]) if job["created_by"] else None,
                                         job["payload"].get("request"), progress=progress)
    except ValueError as exc:
        raise PermanentError(str(exc)) from None
    return {"report_id": report["id"]}


def _run_report_edit(job: dict, progress: Progress) -> dict:
    from app import reports

    p = job["payload"]
    try:
        return reports.revise_report(p["report_id"], p["instruction"], str(job["workspace_id"]),
                                     str(job["created_by"]) if job["created_by"] else None,
                                     section=p.get("section"), progress=progress)
    except (reports.ReportError, KeyError) as exc:
        raise PermanentError(str(exc) if isinstance(exc, reports.ReportError) else "Report not found.") from None


def _run_analyze(job: dict, progress: Progress) -> dict:
    from app.analysis import analyse_workspace

    return analyse_workspace(str(job["workspace_id"]), progress=progress)


def enqueue_analysis(workspace_id: str, user_id: str | None = None, run_last: bool = False) -> dict | None:
    """Queue a workspace analysis unless one is already waiting (a waiting one will see the latest state).
    With run_last, a waiting analysis is moved behind the jobs queued just before it."""
    with connection() as conn:
        waiting = conn.execute(
            "SELECT id FROM jobs WHERE workspace_id = %s AND kind = 'analyze' AND status = 'queued' LIMIT 1",
            (workspace_id,),
        ).fetchone()
        if waiting and run_last:
            conn.execute("UPDATE jobs SET created_at = now() WHERE id = %s", (waiting["id"],))
    if waiting:
        return None
    return enqueue("analyze", workspace_id, user_id, "Compare documents: versions, conflicts, gaps")


def _run_research(job: dict, progress: Progress) -> dict:
    from app.research import agent

    run_id = job["payload"]["run_id"]
    try:
        result = agent.run_research(str(job["workspace_id"]), str(job["created_by"]) if job["created_by"] else None,
                                    run_id, progress=progress)
    except JobCancelled:
        agent.finish_run(run_id, "cancelled")
        raise
    except ValueError as exc:
        agent.finish_run(run_id, "failed")
        raise PermanentError(str(exc)) from None
    except Exception:
        agent.finish_run(run_id, "failed")
        raise
    agent.finish_run(run_id, "succeeded")
    for line in result["log"]:
        add_event(str(job["id"]), line)
    return {"run_id": run_id, "sources": result["sources"], "findings": result["findings"]}


HANDLERS: dict[str, Callable[[dict, Progress], dict]] = {
    "ingest": _run_ingest, "report": _run_report, "report_edit": _run_report_edit, "analyze": _run_analyze, "reindex": _run_reindex,
    "research": _run_research,
}


def _finish(job_id: str, status: str, **fields) -> None:
    sets = ", ".join(f"{k} = %s" for k in fields)
    with connection() as conn:
        conn.execute(
            f"UPDATE jobs SET status = %s, finished_at = now(), worker = NULL{', ' + sets if sets else ''} WHERE id = %s",
            (status, *fields.values(), job_id),
        )


def run_job(job: dict) -> str:
    """Run one claimed job and record the outcome. Returns the final status."""
    settings = get_settings()
    job_id = str(job["id"])
    add_event(job_id, f"Started (attempt {job['attempts']} of {job['max_attempts']}).")
    beat = _Heartbeat(job_id, every=max(1.0, settings.job_stale_seconds / 6))
    beat.start()
    try:
        result = HANDLERS[job["kind"]](job, Progress(job_id))
    except JobCancelled:
        _finish(job_id, "cancelled", stage="Cancelled")
        add_event(job_id, "Cancelled. Nothing was saved.", "warning")
        return "cancelled"
    except (PermanentError, ImportError) as exc:  # a missing package will not fix itself
        _finish(job_id, "failed", error=str(exc))
        add_event(job_id, f"Failed: {exc}", "error")
        return "failed"
    except Exception as exc:  # noqa: BLE001 - any other error is treated as temporary
        log.exception("job %s failed", job_id)
        message = str(exc) or exc.__class__.__name__
        if job["attempts"] < job["max_attempts"]:
            delay = settings.job_retry_base_seconds * 2 ** (job["attempts"] - 1)
            with connection() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'queued', worker = NULL, error = %s, "
                    "run_after = now() + make_interval(secs => %s) WHERE id = %s",
                    (message, delay, job_id),
                )
            add_event(job_id, f"Temporary error: {message}. Retrying in {delay:g} s.", "warning")
            return "queued"
        _finish(job_id, "failed", error=message)
        add_event(job_id, f"Failed after {job['attempts']} attempts: {message}", "error")
        return "failed"
    finally:
        beat.stopped.set()
    # The uploaded bytes are no longer needed once the document is stored.
    _finish(job_id, "succeeded", progress=100, stage="Done", result=Jsonb(result), input=None)
    add_event(job_id, "Done.")
    return "succeeded"


def run_pending(max_jobs: int | None = None) -> int:
    """Run due jobs until the queue is empty (or max_jobs ran). Used by the worker and tests."""
    count = 0
    while max_jobs is None or count < max_jobs:
        job = claim()
        if job is None:
            break
        run_job(job)
        count += 1
    return count


# --------------------------------------------------------------------------- worker thread


class Worker(threading.Thread):
    def __init__(self):
        super().__init__(name="job-worker", daemon=True)
        self.stopped = threading.Event()

    def run(self) -> None:
        settings = get_settings()
        log.info("job worker %s started", WORKER_ID)
        last_recovery = 0.0
        while not self.stopped.is_set():
            try:
                if time.monotonic() - last_recovery > 30:
                    recover_stale()
                    last_recovery = time.monotonic()
                job = claim()
                if job is not None:
                    run_job(job)
                    continue
            except Exception:  # noqa: BLE001 - keep the worker alive (e.g. database restart)
                log.exception("job worker error")
            self.stopped.wait(settings.worker_poll_seconds)

    def stop(self, timeout: float = 5.0) -> None:
        self.stopped.set()
        self.join(timeout)


_worker: Worker | None = None


def start_worker() -> None:
    global _worker
    if _worker is None:
        _worker = Worker()
        _worker.start()


def stop_worker() -> None:
    global _worker
    if _worker is not None:
        _worker.stop()
        _worker = None
