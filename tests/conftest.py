"""Test setup: real PostgreSQL + pgvector, offline FakeProvider instead of Gemini.

Set TEST_DATABASE_URL to a database you can wipe, e.g.
postgresql://postgres@localhost:5432/docintel_test
"""

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://docintel:docintel@localhost:5432/docintel_test"
)
os.environ["LLM_PROVIDER"] = "fake"
os.environ["MIN_SIMILARITY"] = "0.05"
# Tests run queued jobs themselves with jobs.run_pending(), so no background thread.
os.environ["WORKER_ENABLED"] = "false"
os.environ["JOB_RETRY_BASE_SECONDS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import db, jobs  # noqa: E402
from app.llm import FakeProvider, set_provider  # noqa: E402
from app.main import app  # noqa: E402

SAMPLES = ROOT / "samples"


def _sentence_with(text: str, *words: str) -> str | None:
    for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
        clean = re.sub(r"^\[[^\]]*\]\s*", "", sentence).strip()
        if clean and all(w.lower() in clean.lower() for w in words):
            return clean
    return None


def fake_responder(task, prompt, schema):
    """Rule-based stand-in for the LLM, good enough to exercise the whole pipeline."""
    if task == "document_profile":
        name = re.search(r"FILE NAME: (.+)", prompt).group(1)
        approved = "APPROVED" in prompt and "Status: APPROVED" in prompt
        facts = []
        if s := _sentence_with(prompt, "budget is AUD"):
            facts.append({"field": "budget", "value": re.search(r"AUD [\d,]+", s).group(0), "quote": s})
        if s := _sentence_with(prompt, "project manager"):
            facts.append({"field": "project_manager", "value": s[:60], "quote": s})
        # A hallucinated fact: its quote is not in the document and must be dropped.
        facts.append({"field": "client", "value": "Acme Corp", "quote": "The client is Acme Corporation Limited"})
        return {
            "title": name.rsplit(".", 1)[0].replace("_", " "),
            "doc_role": "project_update" if "Update" in name else "risk_register" if "Risk" in name else "proposal",
            "status": "approved" if approved else "proposed",
            "version_label": None,
            "document_date": "2026-08-15" if approved else "2026-03-10",
            "project_name": "Riverside Community Health Hub",
            "summary": "Test summary.",
            "facts": facts,
        }

    if task == "rewrite":
        previous = re.findall(r"^Q: (.+)$", prompt, re.M)[-1]
        latest = prompt.rsplit("LATEST QUESTION:", 1)[1].strip()
        return {"standalone_question": f"{previous} ({latest})"}

    if task == "rerank":
        question = prompt.split("PASSAGES:")[0].lower()
        word = "budget" if "budget" in question else question.split()[-1]
        ids = re.findall(r"^\[(P\d+)\]", prompt, re.M)
        texts = re.split(r"^\[P\d+\].*$", prompt, flags=re.M)[1:]
        return {"grades": [{"id": i, "relevance": 3 if word in t.lower() else 0} for i, t in zip(ids, texts)]}

    if task == "research_plan":
        return {"topics": [{"question": "How fast is the local population growing?", "why": "Demand for the venue.",
                            "search_terms": ["estimated resident population", "LGA"], "places": ["Toowoomba"]}]}

    if task == "research_select":
        ids = re.findall(r"^\d+\. (\S+):", prompt, re.M)
        return {"dataflow_id": ids[0] if ids else None, "reason": "Most recent edition."}

    if task == "research_synthesis":
        line = next(ln for ln in prompt.splitlines() if "Toowoomba" in ln and "CAGR" in ln)
        source = re.findall(r"^\[(E\d+)\]", prompt, re.M)[0]
        return {"findings": [
            {"topic": "Population", "finding": f"The population grew [{source}].", "relevance": "Supports demand.",
             "citations": [{"source_id": source, "quote": line[:80]}]},
            {"topic": "Invented", "finding": "Made up [E1].", "relevance": "-",
             "citations": [{"source_id": "E1", "quote": "Visitors doubled every year since 1990"}]},
        ], "limitations": ["Annual data only."]}

    if task == "workspace_analysis":
        reg = dict(re.findall(r"^(D\d+): \"[^\"]*\" \| file: (\S+)", prompt, re.M))
        by_file = {f: rid for rid, f in reg.items()}
        a = by_file.get("Document_A_Original_Project_Proposal.docx")
        b = by_file.get("Document_B_Approved_Project_Update.pdf")
        c = by_file.get("Document_C_Project_Risk_Register.pdf")
        out = {"relationships": [], "conflicts": [], "gaps": []}
        if a and b:
            out["relationships"] = [
                {"source": b, "target": a, "relation": "supersedes", "explanation": "The update changes the proposal.",
                 "quote": "This update records changes to the project approved after the detailed design review."},
                # Invented evidence: must be dropped by quote verification.
                {"source": a, "target": b, "relation": "references", "explanation": "Made up.",
                 "quote": "This proposal refers to the approved update PU-02."},
            ]
            out["conflicts"] = [
                {"topic": "Total budget", "applies": b, "resolution": "The approved update applies.",
                 "values": [{"document": a, "value": "AUD 2,450,000", "quote": "The proposed total project budget is AUD 2,450,000"},
                            {"document": b, "value": "AUD 2,980,000", "quote": "The approved total project budget is AUD 2,980,000."}]},
                {"topic": "Invented", "applies": b, "resolution": "-",
                 "values": [{"document": a, "value": "1", "quote": "No such sentence exists here."},
                            {"document": b, "value": "2", "quote": "The approved total project budget is AUD 2,980,000."}]},
            ]
        if c:
            out["gaps"] = [
                {"item": "Insurance", "explanation": "Not covered.", "basis": "stated_open", "document": c,
                 "quote": "Insurance arrangements are not covered in this register."},
                {"item": "Funding source", "explanation": "No document names it.", "basis": "not_stated"},
                {"item": "Fake", "explanation": "-", "basis": "stated_open", "document": c, "quote": "Invented quote."},
            ]
        return out

    sources = dict(re.findall(r"\[((?:S|F)\d+)\] [^\n]*\n([^\n]+)", prompt))

    if task == "answer":
        question = prompt.rsplit("QUESTION:", 1)[1].strip().lower()
        if "downside" in question:
            # Cite the finance engine's calculation source, as Gemini does for scenario questions.
            calc = re.search(r"\[(C\d+)\][^\n]*\n(Finance engine[^\n]+)", prompt)
            if calc:
                return {"status": "answered", "answer": f"See the downside scenario [{calc.group(1)}].",
                        "citations": [{"source_id": calc.group(1), "quote": calc.group(2)[:60]}]}
        if "hallucinate" in question:
            return {"status": "answered", "answer": "It is 5 million [S1].",
                    "citations": [{"source_id": "S1", "quote": "the budget is five million dollars exactly"}]}
        keyword = "budget" if "budget" in question else "manager" if "manager" in question else question.split()[-1]
        hits = [(sid, text) for sid, text in sources.items() if keyword in text.lower() and sid.startswith("S")]
        if not hits:
            return {"status": "not_found", "answer": "Not in the documents.", "information_gaps": [question]}
        citations = [{"source_id": sid, "quote": " ".join(text.split()[:8])} for sid, text in hits[:2]]
        conflicts = []
        if len(hits) > 1:
            conflicts = [{"topic": keyword, "resolution": "The approved update applies.",
                          "values": [{"value": "v", "source_id": sid} for sid, _ in hits[:2]]}]
        return {"status": "answered", "answer": f"Answer [{hits[0][0]}] [S999].",
                "applicable_document": "Approved update", "citations": citations, "conflicts": conflicts}

    if task == "report_edit_plan":
        request = prompt.rsplit("CHANGE REQUEST:", 1)[1].lower()
        keys = re.findall(r"^- (\w+): ", prompt, re.M)
        picked = [k for k in keys if k.replace("_", " ") in request or k in request]
        if "summary" in request:
            picked.append("executive_summary")
        if "risk" in request:
            picked.append("risks")
        return {"sections": picked, "reason": "Named in the request."}

    if task in ("report_section", "report_section_edit"):
        key = re.search(r"\(key (\w+)\)", prompt.rsplit("SOURCES:", 1)[1]).group(1)
        sid, text = next(iter(sources.items()))
        calc = re.search(r"\[(C\d+)\][^\n]*\n(Finance engine[^\n]+)", prompt)
        visual = re.search(r"^- (scen-\S+) \(", prompt, re.M) or re.search(r"^- (line-\S+) \(", prompt, re.M)
        out = {"body": f"### Overview\nThe {key} section [{sid}].\n- First point [{sid}].\n- Second point.",
               "citations": [{"source_id": sid, "quote": " ".join(text.split()[:6])}],
               "visuals": [], "tables": [], "gaps": []}
        if calc:
            out["citations"].append({"source_id": calc.group(1), "quote": calc.group(2)[:50]})
        if key == "risks":
            out["tables"] = [{"title": "Key risks", "columns": ["Risk", "Rating", "Mitigation"],
                              "rows": [["Ground contamination", "High", f"Remediate early [{sid}]"]]}]
        if key == "executive_summary":
            out["report_title"] = "Riverside Community Health Hub - Feasibility assessment"
        if key == "scenarios" and visual:
            out["visuals"] = [{"id": visual.group(1), "chart_type": None}, {"id": "invented-chart"}]
        # Models repeat charts in neighbouring sections and add charts to the summary: the code removes them.
        line = re.search(r"^- (line-\S+) \(", prompt, re.M)
        if key in ("financial", "executive_summary") and visual:
            out["visuals"] = [{"id": visual.group(1)}]
        if key == "research" and line:
            out["visuals"] = [{"id": line.group(1)}]
        if key == "executive_summary":
            out["body"] = "### Purpose\n" + out["body"]
        if task == "report_section_edit":
            request = prompt.rsplit("USER REQUEST:", 1)[1].strip()
            out["body"] = f"Revised for: {request} [{sid}]."
            if "chart" in request.lower() and visual:
                out["visuals"] = [{"id": visual.group(1), "chart_type": "line"}]
            out["reply"] = "Rewrote the section."
        return out

    raise AssertionError(f"unexpected task {task}")


@pytest.fixture(scope="session")
def client():
    provider = FakeProvider(fake_responder)
    set_provider(provider)
    with TestClient(app) as test_client:
        test_client.provider = provider
        yield test_client
    set_provider(None)


@pytest.fixture(autouse=True)
def clean_db(client):
    with db.connection() as conn:
        conn.execute("TRUNCATE users, workspaces, documents, reports, report_versions, jobs, document_relations, workspace_analysis, "
                     "research_runs, external_sources CASCADE")
    client.provider.calls.clear()
    yield


def signup(client, email: str, password: str = "correct-horse-1") -> dict:
    """Register a user; return headers for their personal workspace."""
    response = client.post("/api/auth/register", json={"email": email, "name": email.split("@")[0], "password": password})
    assert response.status_code == 201, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['token']}", "X-Workspace-Id": body["workspaces"][0]["id"]}


def finish(client, headers: dict, response) -> dict:
    """A 202 job response: run the queue and return the finished job."""
    assert response.status_code == 202, response.text
    jobs.run_pending()
    return client.get(f"/api/jobs/{response.json()['id']}", headers=headers).json()


def upload(client, headers: dict, path) -> str:
    response = client.post("/api/documents", files={"file": (path.name, path.read_bytes())}, headers=headers)
    job = finish(client, headers, response)
    assert job["status"] == "succeeded", job
    return job["result"]["document_id"]


def make_report(client, headers: dict, request: str | None = None) -> dict:
    job = finish(client, headers, client.post("/api/reports", json={"request": request}, headers=headers))
    assert job["status"] == "succeeded", job
    return client.get(f"/api/reports/{job['result']['report_id']}", headers=headers).json()


@pytest.fixture
def auth(client):
    return signup(client, "owner@example.com")


@pytest.fixture
def uploaded(client, auth):
    return {path.name[:10]: upload(client, auth, path) for path in sorted(SAMPLES.iterdir())}
