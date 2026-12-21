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

    sources = dict(re.findall(r"\[((?:S|F)\d+)\] [^\n]*\n([^\n]+)", prompt))

    if task == "answer":
        question = prompt.rsplit("QUESTION:", 1)[1].strip().lower()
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

    sid, text = next(iter(sources.items()))
    cite = [{"source_id": sid, "quote": " ".join(text.split()[:6])}]
    report = {
        "title": "Riverside Community Health Hub - Project Report",
        "executive_summary": f"Summary [{sid}].",
        "key_findings": [{"finding": "Budget increased", "evidence": f"See [{sid}].", "citations": cite}],
        "risks": [{"risk": "Ground contamination", "rating": "High", "mitigation": "Remediate early", "citations": cite}],
        "information_gaps": ["Insurance arrangements are not covered."],
        "conflicts_noted": ["Budget differs between proposal and approved update."],
        "recommendations": [{"recommendation": "Track remediation", "rationale": "Largest risk.", "citations": cite}],
    }
    if task == "report_edit":
        report["executive_summary"] = "Shorter summary."
        return {"report": report, "reply": "I shortened the executive summary."}
    return report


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
        conn.execute("TRUNCATE users, workspaces, documents, reports, jobs CASCADE")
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
