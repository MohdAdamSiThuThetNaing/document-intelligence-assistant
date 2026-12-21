"""FastAPI application: REST API + single-page web UI."""

from __future__ import annotations

import logging
from datetime import date
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import reports
from app.config import get_settings
from app.db import close_pool, connection, init_schema
from app.ingestion.extract import ExtractionError
from app.ingestion.pipeline import DuplicateDocument, ingest
from app.llm import LLMError
from app.rag.answer import answer_question
from app.rag.retrieve import STATUS_RANK

log = logging.getLogger("docintel")
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_schema()
    yield
    close_pool()


app = FastAPI(title="AI Document Intelligence & Research Assistant", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


class ReportRequest(BaseModel):
    request: str | None = Field(None, max_length=1000)


class ReviseRequest(BaseModel):
    instruction: str = Field(min_length=2, max_length=2000)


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


# --------------------------------------------------------------------------- documents


@app.post("/api/documents", status_code=201)
async def upload_document(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > get_settings().max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"File is larger than {get_settings().max_upload_mb} MB.")
    if not data:
        raise HTTPException(400, "The file is empty.")
    try:
        document_id = ingest(file.filename or "upload", data)
    except DuplicateDocument as dup:
        raise HTTPException(409, f"This file was already uploaded (document {dup.document_id}).") from None
    except ExtractionError as exc:
        raise HTTPException(422, str(exc)) from None
    return get_document(document_id)


@app.get("/api/documents")
def list_documents():
    with connection() as conn:
        docs = conn.execute(
            """SELECT d.id, d.filename, d.file_type, d.title, d.doc_role, d.status, d.version_label,
                      d.document_date, d.page_count, d.ocr_pages, d.extraction_method, d.created_at,
                      (SELECT count(*) FROM chunks c WHERE c.document_id = d.id) AS chunk_count,
                      (SELECT count(*) FROM facts f WHERE f.document_id = d.id) AS fact_count
               FROM documents d"""
        ).fetchall()
    # Same authority order the answers use: approved first, then most recent.
    docs.sort(key=lambda d: (STATUS_RANK.get(d["status"] or "unknown", 1), d["document_date"] or date.min), reverse=True)
    for rank, doc in enumerate(docs, start=1):
        doc["rank"] = rank
    return docs


@app.get("/api/documents/{document_id}")
def get_document(document_id: str):
    with connection() as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = %s", (document_id,)).fetchone()
        if doc is None:
            raise HTTPException(404, "Document not found.")
        doc["facts"] = conn.execute(
            "SELECT field, value, quote, page, section FROM facts WHERE document_id = %s ORDER BY id",
            (document_id,),
        ).fetchall()
        doc["chunks"] = conn.execute(
            "SELECT chunk_index, page_start, page_end, section, content FROM chunks "
            "WHERE document_id = %s ORDER BY chunk_index",
            (document_id,),
        ).fetchall()
    doc.pop("file_hash", None)
    return doc


@app.delete("/api/documents/{document_id}", status_code=204)
def delete_document(document_id: str):
    with connection() as conn:
        result = conn.execute("DELETE FROM documents WHERE id = %s", (document_id,))
    if result.rowcount == 0:
        raise HTTPException(404, "Document not found.")
    return Response(status_code=204)


# --------------------------------------------------------------------------- Q&A


@app.post("/api/ask")
def ask(body: AskRequest):
    return answer_question(body.question)


# --------------------------------------------------------------------------- reports


@app.post("/api/reports", status_code=201)
def create_report(body: ReportRequest):
    try:
        return reports.generate_report(body.request)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/api/reports")
def list_reports():
    return reports.list_reports()


@app.get("/api/reports/{report_id}")
def get_report(report_id: str):
    report = reports.get_report(report_id)
    if report is None:
        raise HTTPException(404, "Report not found.")
    return report


@app.post("/api/reports/{report_id}/messages")
def revise_report(report_id: str, body: ReviseRequest):
    try:
        return reports.revise_report(report_id, body.instruction)
    except KeyError:
        raise HTTPException(404, "Report not found.") from None


@app.get("/api/reports/{report_id}/export")
def export_report(report_id: str, format: str = "md"):
    report = reports.get_report(report_id)
    if report is None:
        raise HTTPException(404, "Report not found.")
    if format == "docx":
        return Response(
            reports.report_to_docx(report_id),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": 'attachment; filename="report.docx"'},
        )
    return Response(
        report["markdown"],
        media_type="text/markdown",
        headers={"Content-Disposition": 'attachment; filename="report.md"'},
    )
