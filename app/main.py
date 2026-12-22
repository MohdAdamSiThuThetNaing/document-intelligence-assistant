"""FastAPI application: REST API + single-page web UI."""

from __future__ import annotations

import hashlib
import logging
import uuid
from urllib.parse import quote
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import jobs, report_export, reports, suggestions
from app.auth import (
    Context, authenticate, create_token, create_user, current_user, require_role, workspaces_for,
)
from app.config import get_settings
from app.db import close_pool, connection, init_schema
from app.ingestion.validation import UploadRejected, validate_upload
from app.llm import LLMError
from app.rag.answer import answer_question
from app.analysis import get_analysis
from app.finance.engine import finance_for_workspace
from app.rag import conversation
from app.research import agent as research_agent
from app.research.http import FetchFailed, FetchRefused
from app.rag.retrieve import Filters, document_register

log = logging.getLogger("docintel")
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_schema()
    if get_settings().worker_enabled:
        jobs.start_worker()
    yield
    jobs.stop_worker()
    close_pool()


app = FastAPI(title="AI Document Intelligence & Research Assistant", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class AskFilters(BaseModel):
    document_ids: list[uuid.UUID] | None = None
    doc_roles: list[str] | None = None
    file_types: list[str] | None = None
    include_superseded: bool = True


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    conversation_id: uuid.UUID | None = None
    filters: AskFilters | None = None
    # None: the question decides; True/False: always / never use external research.
    include_external: bool | None = None


class ResearchSourceRequest(BaseModel):
    url: str = Field(min_length=10, max_length=2000)


class ReportRequest(BaseModel):
    request: str | None = Field(None, max_length=1000)


class ReviseRequest(BaseModel):
    instruction: str = Field(min_length=2, max_length=2000)
    section: str | None = Field(None, description="Limit the change to this section key")


class SectionTextRequest(BaseModel):
    body: str = Field(min_length=1, max_length=20000)


class RegisterRequest(BaseModel):
    email: str = Field(max_length=200)
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class WorkspaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class MemberRequest(BaseModel):
    email: str = Field(max_length=200)
    role: str = Field(pattern="^(owner|editor|viewer)$")


Viewer = Depends(require_role("viewer"))
Editor = Depends(require_role("editor"))
Owner = Depends(require_role("owner"))


@app.exception_handler(LLMError)
async def llm_error(_, exc: LLMError):
    log.exception("LLM error")
    return PlainTextResponse(f"AI service error: {exc}", status_code=502)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC / "favicon-32.png", media_type="image/png")


@app.get("/api/health")
def health():
    with connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


# --------------------------------------------------------------------------- auth


@app.post("/api/auth/register", status_code=201)
def register(body: RegisterRequest):
    if not get_settings().allow_registration:
        raise HTTPException(403, "Self-registration is disabled. Ask an administrator for an account.")
    user = create_user(body.email, body.name, body.password)
    return {"token": create_token(user["id"]), "user": user, "workspaces": workspaces_for(user["id"])}


@app.post("/api/auth/login")
def login(body: LoginRequest):
    user = authenticate(body.email, body.password)
    return {"token": create_token(user["id"]), "user": user, "workspaces": workspaces_for(user["id"])}


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return {"user": user, "workspaces": workspaces_for(user["id"])}


# --------------------------------------------------------------------------- workspaces


@app.post("/api/workspaces", status_code=201)
def create_workspace(body: WorkspaceRequest, user: dict = Depends(current_user)):
    workspace_id = str(uuid.uuid4())
    with connection() as conn, conn.transaction():
        conn.execute("INSERT INTO workspaces (id, name) VALUES (%s,%s)", (workspace_id, body.name.strip()))
        conn.execute(
            "INSERT INTO memberships (user_id, workspace_id, role) VALUES (%s,%s,'owner')", (user["id"], workspace_id)
        )
    return {"id": workspace_id, "name": body.name.strip(), "role": "owner"}


@app.get("/api/workspaces/members")
def list_members(ctx: Context = Viewer):
    with connection() as conn:
        return conn.execute(
            "SELECT u.email, u.name, m.role FROM memberships m JOIN users u ON u.id = m.user_id "
            "WHERE m.workspace_id = %s ORDER BY m.created_at",
            (ctx.workspace_id,),
        ).fetchall()


@app.post("/api/workspaces/members", status_code=201)
def add_member(body: MemberRequest, ctx: Context = Owner):
    with connection() as conn:
        user = conn.execute("SELECT id FROM users WHERE email = %s", (body.email.strip().lower(),)).fetchone()
        if user is None:
            raise HTTPException(404, "No account uses this email. Ask the person to register first.")
        conn.execute(
            "INSERT INTO memberships (user_id, workspace_id, role) VALUES (%s,%s,%s) "
            "ON CONFLICT (user_id, workspace_id) DO UPDATE SET role = EXCLUDED.role",
            (user["id"], ctx.workspace_id, body.role),
        )
    return {"email": body.email.strip().lower(), "role": body.role}


# --------------------------------------------------------------------------- documents


@app.post("/api/documents", status_code=202)
async def upload_document(file: UploadFile = File(...), replaces: str | None = None, ctx: Context = Editor):
    """Validate the file now, then process it in the background. Returns the job to poll.

    With `?replaces=<document id>` the upload is a new version of that document: the old version
    stays in the register as superseded history.
    """
    data = await file.read()
    try:
        filename, file_type = validate_upload(file.filename or "upload", data)
    except UploadRejected as exc:
        raise HTTPException(exc.status, str(exc)) from None
    if replaces:
        try:
            replaces = str(uuid.UUID(replaces))
        except ValueError:
            raise HTTPException(404, "The document to replace was not found.") from None
    file_hash = hashlib.sha256(data).hexdigest()
    with connection() as conn:
        if replaces:
            old = conn.execute(
                "SELECT id FROM documents WHERE id = %s AND workspace_id = %s", (replaces, ctx.workspace_id)
            ).fetchone()
            if old is None:
                raise HTTPException(404, "The document to replace was not found.")
        existing = conn.execute(
            "SELECT id FROM documents WHERE workspace_id = %s AND file_hash = %s", (ctx.workspace_id, file_hash)
        ).fetchone()
    if existing:
        if replaces and str(existing["id"]) == replaces:
            raise HTTPException(409, "This file is identical to the current version. Use Reindex to process it again.")
        raise HTTPException(409, f"This file is already in the workspace (document {existing['id']}).")
    if jobs.active_ingest_with_hash(ctx.workspace_id, file_hash):
        raise HTTPException(409, "This file is already being processed.")
    label = f"Replace with {filename}" if replaces else f"Process {filename}"
    return jobs.enqueue(
        "ingest", ctx.workspace_id, ctx.user_id, label,
        {"filename": filename, "file_type": file_type, "file_hash": file_hash, "size": len(data), "replaces": replaces},
        data,
    )


@app.post("/api/documents/reindex", status_code=202)
def reindex_all(ctx: Context = Editor):
    """Rebuild text, facts and passages of every document from its stored original file."""
    return jobs.reindex(ctx.workspace_id, ctx.user_id)


@app.post("/api/documents/{document_id}/reindex", status_code=202)
def reindex_document(document_id: str, ctx: Context = Editor):
    result = jobs.reindex(ctx.workspace_id, ctx.user_id, [document_id])
    if not result["queued"]:
        if not result["skipped"]:
            raise HTTPException(404, "Document not found.")
        raise HTTPException(409, result["skipped"][0]["reason"])
    return result["queued"][0]


MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
}


@app.get("/api/documents/{document_id}/file")
def download_original(document_id: str, ctx: Context = Viewer):
    with connection() as conn:
        row = conn.execute(
            "SELECT d.filename, d.file_type, f.data FROM documents d JOIN document_files f ON f.document_id = d.id "
            "WHERE d.id = %s AND d.workspace_id = %s",
            (document_id, ctx.workspace_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "The original file is not stored for this document.")
    return Response(
        bytes(row["data"]), media_type=MEDIA_TYPES.get(row["file_type"], "application/octet-stream"),
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(row['filename'])}"},
    )


@app.get("/api/documents")
def list_documents(ctx: Context = Viewer):
    with connection() as conn:
        rows = conn.execute(
            """SELECT d.id, d.filename, d.file_type, d.title, d.doc_role, d.status, d.version_label,
                      d.document_date, d.page_count, d.ocr_pages, d.extraction_method, d.created_at,
                      d.data_summary, d.quality_notes, d.indexed_at,
                      EXISTS (SELECT 1 FROM document_files f WHERE f.document_id = d.id) AS has_original,
                      (SELECT count(*) FROM chunks c WHERE c.document_id = d.id) AS chunk_count,
                      (SELECT count(*) FROM facts f WHERE f.document_id = d.id) AS fact_count
               FROM documents d WHERE d.workspace_id = %s""",
            (ctx.workspace_id,),
        ).fetchall()
    # Same authority order the answers use: superseded last, approved first, then most recent.
    by_id = {str(r["id"]): r for r in rows}
    docs = []
    for entry in document_register(ctx.workspace_id):
        doc = by_id[str(entry["id"])]
        doc.update(rank=entry["precedence"], superseded_by=entry["superseded_by"])
        docs.append(doc)
    return docs


@app.get("/api/documents/{document_id}")
def get_document(document_id: str, ctx: Context = Viewer):
    with connection() as conn:
        doc = conn.execute(
            "SELECT * FROM documents WHERE id = %s AND workspace_id = %s", (document_id, ctx.workspace_id)
        ).fetchone()
        if doc is None:
            raise HTTPException(404, "Document not found.")
        doc["facts"] = conn.execute(
            "SELECT field, value, quote, page, section, cell_range FROM facts WHERE document_id = %s ORDER BY id",
            (document_id,),
        ).fetchall()
        doc["chunks"] = conn.execute(
            "SELECT chunk_index, page_start, page_end, section, cell_range, content FROM chunks "
            "WHERE document_id = %s ORDER BY chunk_index",
            (document_id,),
        ).fetchall()
    doc.pop("file_hash", None)
    doc.pop("structured", None)  # parsed cells: used by calculations, too large for this view
    return doc


@app.delete("/api/documents/{document_id}", status_code=204)
def delete_document(document_id: str, ctx: Context = Editor):
    with connection() as conn:
        result = conn.execute(
            "DELETE FROM documents WHERE id = %s AND workspace_id = %s", (document_id, ctx.workspace_id)
        )
    if result.rowcount == 0:
        raise HTTPException(404, "Document not found.")
    jobs.enqueue_analysis(ctx.workspace_id, ctx.user_id)
    return Response(status_code=204)


# --------------------------------------------------------------------------- Q&A


@app.post("/api/ask")
def ask(body: AskRequest, ctx: Context = Viewer):
    filters = None
    if body.filters:
        f = body.filters
        filters = Filters([str(d) for d in f.document_ids] if f.document_ids else None, f.doc_roles or None,
                          f.file_types or None, f.include_superseded)
    try:
        return answer_question(body.question, ctx.workspace_id, ctx.user_id,
                               str(body.conversation_id) if body.conversation_id else None, filters,
                               body.include_external)
    except conversation.ConversationNotFound:
        raise HTTPException(404, "Conversation not found.") from None


@app.get("/api/conversations")
def conversations(ctx: Context = Viewer):
    return conversation.list_conversations(ctx.workspace_id, ctx.user_id)


@app.get("/api/conversations/{conversation_id}")
def conversation_turns(conversation_id: uuid.UUID, ctx: Context = Viewer):
    try:
        turns = conversation.load(str(conversation_id), ctx.workspace_id, ctx.user_id)
    except conversation.ConversationNotFound:
        raise HTTPException(404, "Conversation not found.") from None
    return {"id": str(conversation_id), "turns": turns}


# --------------------------------------------------------------------------- reports


@app.post("/api/reports", status_code=202)
def create_report(body: ReportRequest, ctx: Context = Editor):
    """Generate a report in the background. Returns the job to poll."""
    with connection() as conn:
        has_documents = conn.execute(
            "SELECT 1 FROM documents WHERE workspace_id = %s LIMIT 1", (ctx.workspace_id,)
        ).fetchone()
    if not has_documents:
        raise HTTPException(400, "Upload at least one document before generating a report.")
    request = (body.request or "").strip() or None
    label = f"Report: {request}" if request else "Report"
    return jobs.enqueue("report", ctx.workspace_id, ctx.user_id, label[:120], {"request": request})


@app.get("/api/reports")
def list_reports(ctx: Context = Viewer):
    return reports.list_reports(ctx.workspace_id)


@app.get("/api/reports/{report_id}")
def get_report(report_id: str, ctx: Context = Viewer):
    report = reports.get_report(report_id, ctx.workspace_id)
    if report is None:
        raise HTTPException(404, "Report not found.")
    return report


@app.post("/api/reports/{report_id}/messages", status_code=202)
def revise_report(report_id: str, body: ReviseRequest, ctx: Context = Editor):
    """Request a change in plain language. Runs in the background: only the sections the request is
    about are rewritten, the others are kept, and the result is a new version."""
    report = reports.get_report(report_id, ctx.workspace_id)
    if report is None:
        raise HTTPException(404, "Report not found.")
    if report["format"] != reports.FORMAT:
        raise HTTPException(409, "This report was made by an earlier version of the app. Generate a new report to edit it.")
    if body.section and body.section not in reports.SPEC:
        raise HTTPException(400, f"Unknown section '{body.section}'.")
    if any(j["kind"] == "report_edit" and j["status"] in ("queued", "running") and (j.get("payload") or {}).get("report_id") == report_id
           for j in jobs.list_jobs(ctx.workspace_id, 20)):
        raise HTTPException(409, "A change to this report is already running. Wait for it to finish.")
    label = f"Edit report: {body.instruction}"[:120]
    return jobs.enqueue("report_edit", ctx.workspace_id, ctx.user_id, label,
                        {"report_id": report_id, "instruction": body.instruction, "section": body.section})


@app.put("/api/reports/{report_id}/sections/{key}")
def edit_section(report_id: str, key: str, body: SectionTextRequest, ctx: Context = Editor):
    """Save your own edit of one section's text as a new version."""
    try:
        return reports.edit_section_text(report_id, key, body.body, ctx.workspace_id, ctx.user_id)
    except KeyError:
        raise HTTPException(404, "Report not found.") from None
    except reports.ReportError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/api/reports/{report_id}/versions")
def report_versions(report_id: str, ctx: Context = Viewer):
    versions = reports.list_versions(report_id, ctx.workspace_id)
    if versions is None:
        raise HTTPException(404, "Report not found.")
    return versions


@app.get("/api/reports/{report_id}/versions/{version}")
def report_version(report_id: str, version: int, ctx: Context = Viewer):
    data = reports.get_version(report_id, version, ctx.workspace_id)
    if data is None:
        raise HTTPException(404, "Version not found.")
    return data


@app.post("/api/reports/{report_id}/versions/{version}/restore")
def restore_report_version(report_id: str, version: int, ctx: Context = Editor):
    try:
        return reports.restore_version(report_id, version, ctx.workspace_id, ctx.user_id)
    except KeyError:
        raise HTTPException(404, "Version not found.") from None
    except reports.ReportError as exc:
        raise HTTPException(409, str(exc)) from None


EXPORTS = {
    "pdf": ("application/pdf", report_export.to_pdf),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", report_export.to_docx),
}


@app.get("/api/reports/{report_id}/export")
def export_report(report_id: str, format: str = "pdf", version: int | None = None, ctx: Context = Viewer):
    report = (reports.get_version(report_id, version, ctx.workspace_id) if version
              else reports.get_report(report_id, ctx.workspace_id))
    if report is None:
        raise HTTPException(404, "Report not found.")
    if format == "md":
        body, media = report["markdown"].encode(), "text/markdown"
    elif format in EXPORTS:
        media, render = EXPORTS[format]
        try:
            body = render(report)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
    else:
        raise HTTPException(400, "format must be pdf, docx or md.")
    name = report_export.filename(report, format)
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --------------------------------------------------------------------------- financial calculations


@app.get("/api/suggestions")
def suggested_questions(ctx: Context = Viewer):
    """Questions built from what this workspace's documents, analysis, calculations and research contain."""
    return suggestions.suggestions(ctx.workspace_id)


@app.get("/api/finance")
def finance(ctx: Context = Viewer):
    """Deterministic recalculation of spreadsheets (formula check, scenarios) and data-table growth."""
    return finance_for_workspace(ctx.workspace_id)


# --------------------------------------------------------------------------- external research


@app.get("/api/research")
def research_status(ctx: Context = Viewer):
    """The latest research run (plan, findings, log) and the external sources it uses."""
    result = research_agent.latest(ctx.workspace_id)
    pending = [j for j in jobs.list_jobs(ctx.workspace_id, limit=10)
               if j["kind"] == "research" and j["status"] in ("queued", "running")]
    result["pending_job"] = pending[0] if pending else None
    return result


@app.post("/api/research", status_code=202)
def start_research(ctx: Context = Editor):
    with connection() as conn:
        if not conn.execute("SELECT 1 FROM documents WHERE workspace_id = %s LIMIT 1", (ctx.workspace_id,)).fetchone():
            raise HTTPException(400, "Add project documents before running research.")
    if any(j["kind"] == "research" and j["status"] in ("queued", "running") for j in jobs.list_jobs(ctx.workspace_id, 20)):
        raise HTTPException(409, "Research is already running.")
    run_id = research_agent.create_run(ctx.workspace_id, ctx.user_id)
    return jobs.enqueue("research", ctx.workspace_id, ctx.user_id, "External research", {"run_id": run_id})


@app.post("/api/research/sources", status_code=201)
def add_research_source(body: ResearchSourceRequest, ctx: Context = Editor):
    """Add a page from an allowed official domain as an external source."""
    try:
        return research_agent.add_web_source(ctx.workspace_id, body.url.strip(), ctx.user_id)
    except FetchRefused as exc:
        raise HTTPException(400, str(exc)) from None
    except FetchFailed as exc:
        raise HTTPException(502, str(exc)) from None


@app.delete("/api/research/sources/{source_id}", status_code=204)
def remove_research_source(source_id: uuid.UUID, ctx: Context = Editor):
    with connection() as conn:
        result = conn.execute("DELETE FROM external_sources WHERE id = %s AND workspace_id = %s",
                              (str(source_id), ctx.workspace_id))
    if result.rowcount == 0:
        raise HTTPException(404, "Source not found.")
    return Response(status_code=204)


# --------------------------------------------------------------------------- document analysis


@app.get("/api/analysis")
def analysis(ctx: Context = Viewer):
    """Relationships between documents, conflicts between them, and information gaps."""
    result = get_analysis(ctx.workspace_id)
    pending = [j for j in jobs.list_jobs(ctx.workspace_id, limit=10)
               if j["kind"] == "analyze" and j["status"] in ("queued", "running")]
    result["pending_job"] = pending[0] if pending else None
    return result


@app.post("/api/analysis", status_code=202)
def rerun_analysis(ctx: Context = Editor):
    job = jobs.enqueue_analysis(ctx.workspace_id, ctx.user_id)
    if job is None:
        raise HTTPException(409, "An analysis is already waiting to run.")
    return job


# --------------------------------------------------------------------------- background jobs


@app.get("/api/jobs")
def list_jobs(ctx: Context = Viewer):
    return jobs.list_jobs(ctx.workspace_id)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, ctx: Context = Viewer):
    job = jobs.get_job(job_id, ctx.workspace_id)
    if job is None:
        raise HTTPException(404, "Job not found.")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, ctx: Context = Editor):
    try:
        return jobs.request_cancel(job_id, ctx.workspace_id)
    except KeyError:
        raise HTTPException(404, "Job not found.") from None
    except jobs.JobStateError as exc:
        raise HTTPException(409, str(exc)) from None


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: str, ctx: Context = Editor):
    try:
        return jobs.retry(job_id, ctx.workspace_id)
    except KeyError:
        raise HTTPException(404, "Job not found.") from None
    except jobs.JobStateError as exc:
        raise HTTPException(409, str(exc)) from None
