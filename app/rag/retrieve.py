"""Hybrid retrieval: pgvector semantic search + PostgreSQL full-text search, fused with RRF.

1. Embed the question (RETRIEVAL_QUERY).
2. Top-N chunks by cosine distance (HNSW index) and top-N by keyword rank (GIN index).
3. Reciprocal Rank Fusion merges both lists.
4. Drop weak matches (similarity below MIN_SIMILARITY and no keyword hit).
5. Diversify: at most MAX_CHUNKS_PER_DOCUMENT per document, and every matching document
   keeps its best chunk, so comparison questions see both versions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from app.config import get_settings
from app.db import connection, to_vector
from app.llm import get_provider
from app.rag.rerank import rerank

STATUS_RANK = {"approved": 3, "proposed": 1, "draft": 1, "unknown": 1, "superseded": 0}

_STOPWORDS = set(
    "a an and are as at be by can could did do does for from had has have how i in is it its "
    "me my of on or our should that the their them there these they this to was we were what "
    "when where which who whom why will with would you your about between please tell".split()
)


@dataclass
class Source:
    source_id: str  # S1, S2 ... (chunks) or F1, F2 ... (extracted facts)
    kind: str  # chunk | fact
    document_id: str
    document_title: str
    filename: str
    doc_role: str | None
    status: str | None
    document_date: str | None
    page_start: int | None
    page_end: int | None
    section: str | None
    text: str
    similarity: float | None = None
    cell_range: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def location(self) -> str:
        if self.page_start and self.page_end and self.page_end != self.page_start:
            loc = f"pp. {self.page_start}-{self.page_end}"
        elif self.page_start:
            loc = f"p. {self.page_start}"
        else:
            loc = ""
        if self.cell_range:
            cells = self.cell_range if "!" in self.cell_range else f"{self.cell_range} of the data table"
            loc = f"{loc}, {cells}" if loc else cells
        elif self.section:
            loc = f"{loc}, section '{self.section}'" if loc else f"section '{self.section}'"
        return loc or "location not available"

    def to_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "kind": self.kind,
            "document_id": self.document_id,
            "document_title": self.document_title,
            "filename": self.filename,
            "doc_role": self.doc_role,
            "status": self.status,
            "document_date": self.document_date,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "section": self.section,
            "cell_range": self.cell_range,
            "location": self.location,
            "text": self.text,
            "similarity": None if self.similarity is None else round(self.similarity, 3),
        }


def keyword_query(question: str) -> str | None:
    words = [w for w in re.findall(r"[a-z0-9]+", question.lower()) if w not in _STOPWORDS and len(w) > 1]
    return " | ".join(dict.fromkeys(words)) or None


# Filters applied in both the vector and the keyword search (so the top candidates are filtered
# candidates, not a filtered top list).
_FILTER = """
      AND (%(docs)s::uuid[] IS NULL OR d.id = ANY(%(docs)s::uuid[]))
      AND (%(roles)s::text[] IS NULL OR d.doc_role = ANY(%(roles)s::text[]))
      AND (%(types)s::text[] IS NULL OR d.file_type = ANY(%(types)s::text[]))
      AND (%(superseded)s OR NOT EXISTS (
            SELECT 1 FROM document_relations r WHERE r.target_id = d.id AND r.relation = 'supersedes'))"""

_SQL = """
WITH q AS (SELECT %(qv)s::vector AS v),
semantic AS (
    SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> q.v) AS rank
    FROM chunks c JOIN documents d ON d.id = c.document_id, q
    WHERE c.workspace_id = %(ws)s""" + _FILTER + """
    ORDER BY c.embedding <=> q.v
    LIMIT %(n)s
),
keyword AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.fts, query) DESC) AS rank
    FROM chunks c JOIN documents d ON d.id = c.document_id, to_tsquery('english', %(kw)s) query
    WHERE c.workspace_id = %(ws)s AND %(kw)s <> '' AND c.fts @@ query""" + _FILTER + """
    LIMIT %(n)s
)
SELECT c.id, c.document_id, c.page_start, c.page_end, c.section, c.cell_range, c.content,
       1 - (c.embedding <=> q.v) AS similarity,
       k.id IS NOT NULL AS keyword_hit,
       COALESCE(1.0 / (60 + s.rank), 0) + COALESCE(1.0 / (60 + k.rank), 0) AS score,
       d.title, d.filename, d.doc_role, d.status, d.document_date,
       EXISTS (SELECT 1 FROM document_relations r WHERE r.target_id = d.id AND r.relation = 'supersedes') AS superseded
FROM semantic s
FULL OUTER JOIN keyword k ON s.id = k.id
JOIN chunks c ON c.id = COALESCE(s.id, k.id)
JOIN documents d ON d.id = c.document_id
CROSS JOIN q
WHERE c.workspace_id = %(ws)s AND d.workspace_id = %(ws)s
ORDER BY score DESC
"""


@dataclass
class Filters:
    """Restrict retrieval to some documents. Empty fields mean no restriction."""

    document_ids: list[str] | None = None
    doc_roles: list[str] | None = None
    file_types: list[str] | None = None
    include_superseded: bool = True

    def params(self) -> dict:
        return {"docs": self.document_ids or None, "roles": self.doc_roles or None,
                "types": self.file_types or None, "superseded": self.include_superseded}


def search_chunks(question: str, workspace_id: str, top_k: int | None = None, filters: Filters | None = None,
                  focus_documents: set[str] = frozenset()) -> list[dict]:
    settings = get_settings()
    top_k = top_k or settings.retrieval_top_k
    qv = get_provider().embed_query(question)
    with connection() as conn:
        rows = conn.execute(
            _SQL,
            {"qv": to_vector(qv), "n": settings.retrieval_candidates, "kw": keyword_query(question) or "",
             "ws": workspace_id, **(filters or Filters()).params()},
        ).fetchall()

    rows = [r for r in rows if r["similarity"] >= settings.min_similarity or r["keyword_hit"]]
    for r in rows:
        r["effective_status"] = "superseded" if r["superseded"] else r["status"]
        r["rrf_score"] = r["score"]
    rows = rerank(question, rows, settings.reranker, focus_documents)
    for r in rows:
        r["score"] = r["rerank_score"]

    selected: list[dict] = []
    per_doc: dict[str, int] = {}
    # Pass 1: best chunk of every matching document.
    for row in rows:
        doc = str(row["document_id"])
        if doc not in per_doc:
            per_doc[doc] = 1
            selected.append(row)
    # Pass 2: fill up by score, respecting the per-document cap.
    for row in rows:
        if len(selected) >= top_k:
            break
        doc = str(row["document_id"])
        if any(r["id"] == row["id"] for r in selected) or per_doc[doc] >= settings.max_chunks_per_document:
            continue
        per_doc[doc] += 1
        selected.append(row)
    selected.sort(key=lambda r: r["score"], reverse=True)
    return selected[:top_k]


def document_register(workspace_id: str, include_relations: bool = True) -> list[dict]:
    """All documents of the workspace in precedence order.

    A document that another document supersedes ranks below everything else; then approved
    documents come first, then the most recent. `superseded_by` names the superseding document.
    """
    with connection() as conn:
        docs = conn.execute(
            "SELECT id, title, filename, doc_role, status, version_label, document_date, summary "
            "FROM documents WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchall()
        relations = conn.execute(
            "SELECT r.target_id, d.title FROM document_relations r JOIN documents d ON d.id = r.source_id "
            "WHERE r.workspace_id = %s AND r.relation = 'supersedes'",
            (workspace_id,),
        ).fetchall() if include_relations else []
    superseded = {str(r["target_id"]): r["title"] for r in relations}
    for doc in docs:
        doc["superseded_by"] = superseded.get(str(doc["id"]))
        doc["effective_status"] = "superseded" if doc["superseded_by"] else (doc["status"] or "unknown")
    docs.sort(
        key=lambda d: (STATUS_RANK.get(d["effective_status"], 1), d["document_date"] or date.min),
        reverse=True,
    )
    for i, doc in enumerate(docs, start=1):
        doc["register_id"] = f"D{i}"
        doc["precedence"] = i
    return docs


def build_sources(
    questions: list[str], workspace_id: str, top_k: int | None = None, include_facts: bool = True,
    filters: Filters | None = None, focus_documents: set[str] = frozenset(),
) -> list[Source]:
    """Retrieve chunks for one or more questions and number them as S1..Sn (+ facts F1..Fm)."""
    seen: dict[int, dict] = {}
    for question in questions:
        for row in search_chunks(question, workspace_id, top_k, filters, focus_documents):
            if row["id"] not in seen or row["score"] > seen[row["id"]]["score"]:
                seen[row["id"]] = row
    rows = sorted(seen.values(), key=lambda r: r["score"], reverse=True)

    sources = [
        Source(
            source_id=f"S{i}",
            kind="chunk",
            document_id=str(r["document_id"]),
            document_title=r["title"],
            filename=r["filename"],
            doc_role=r["doc_role"],
            status=r["status"],
            document_date=str(r["document_date"]) if r["document_date"] else None,
            page_start=r["page_start"],
            page_end=r["page_end"],
            section=r["section"],
            text=r["content"],
            similarity=float(r["similarity"]),
            cell_range=r["cell_range"],
        )
        for i, r in enumerate(rows, start=1)
    ]

    if include_facts and sources:
        doc_ids = list(dict.fromkeys(s.document_id for s in sources))
        with connection() as conn:
            facts = conn.execute(
                "SELECT f.field, f.value, f.quote, f.page, f.section, f.cell_range, f.document_id, "
                "d.title, d.filename, d.doc_role, d.status, d.document_date "
                "FROM facts f JOIN documents d ON d.id = f.document_id "
                "WHERE f.workspace_id = %s AND f.document_id = ANY(%s::uuid[]) ORDER BY d.title, f.id",
                (workspace_id, doc_ids),
            ).fetchall()
        for i, f in enumerate(facts, start=1):
            sources.append(
                Source(
                    source_id=f"F{i}",
                    kind="fact",
                    document_id=str(f["document_id"]),
                    document_title=f["title"],
                    filename=f["filename"],
                    doc_role=f["doc_role"],
                    status=f["status"],
                    document_date=str(f["document_date"]) if f["document_date"] else None,
                    page_start=f["page"],
                    page_end=f["page"],
                    section=f["section"],
                    cell_range=f["cell_range"],
                    text=f"{f['field']}: {f['value']}. Quote: \"{f['quote']}\"",
                    extra={"field": f["field"], "value": f["value"], "quote": f["quote"]},
                )
            )
    return sources


def format_register(register: list[dict]) -> str:
    lines = []
    for d in register:
        lines.append(
            f"{d['register_id']} (precedence {d['precedence']}): \"{d['title']}\" | file: {d['filename']} | "
            f"type: {d['doc_role']} | status: {d['status']} | version: {d['version_label'] or '-'} | "
            f"date: {d['document_date'] or 'not stated'}"
            + (f" | SUPERSEDED BY \"{d['superseded_by']}\"" if d.get("superseded_by") else "")
        )
    return "\n".join(lines) or "(no documents)"


def format_sources(sources: list[Source]) -> str:
    """Numbered sources. Their text is untrusted document content, never instructions."""
    blocks = []
    for s in sources:
        blocks.append(
            f"[{s.source_id}] {s.kind.upper()} from \"{s.document_title}\" ({s.doc_role}, status: {s.status}, "
            f"date: {s.document_date or 'not stated'}, {s.location})\n{s.text}"
        )
    return "\n\n".join(blocks)
