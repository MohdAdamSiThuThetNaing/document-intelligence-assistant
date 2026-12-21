from app.rag.retrieve import document_register
from tests.conftest import SAMPLES


def test_upload_stores_documents_chunks_and_verified_facts(client, auth, uploaded):
    docs = client.get("/api/documents", headers=auth).json()
    assert len(docs) == 3
    scanned = next(d for d in docs if d["filename"].startswith("Document_B"))
    assert scanned["extraction_method"] == "ocr" and scanned["ocr_pages"] == [1]
    assert all(d["chunk_count"] > 0 for d in docs)

    detail = client.get(f"/api/documents/{uploaded['Document_B']}", headers=auth).json()
    fields = {f["field"] for f in detail["facts"]}
    assert "budget" in fields
    assert "client" not in fields  # hallucinated fact (quote not in document) was dropped
    assert detail["status"] == "approved"


def test_duplicate_and_invalid_uploads(client, auth, uploaded):
    path = SAMPLES / "Document_C_Project_Risk_Register.pdf"
    assert client.post("/api/documents", files={"file": (path.name, path.read_bytes())}, headers=auth).status_code == 409
    assert client.post("/api/documents", files={"file": ("x.txt", b"hello")}, headers=auth).status_code == 415


def test_register_ranks_approved_document_first(client, auth, uploaded):
    register = document_register(auth["X-Workspace-Id"])
    assert register[0]["status"] == "approved"
    assert register[0]["register_id"] == "D1"


def test_answer_has_verified_citations_and_conflict(client, auth, uploaded):
    body = client.post("/api/ask", json={"question": "What is the currently approved project budget?"}, headers=auth).json()
    assert body["status"] == "answered"
    assert body["citations"] and all(c["verified"] for c in body["citations"])
    assert body["citations"][0]["location"]
    assert "[S999]" not in body["answer"]  # unknown source markers are removed
    assert body["conflicts"] and body["conflicts"][0]["values"][0]["document_title"]


def test_unsupported_answer_is_downgraded(client, auth, uploaded):
    body = client.post("/api/ask", json={"question": "Please hallucinate the budget"}, headers=auth).json()
    assert body["status"] == "not_found"
    assert body["warnings"]


def test_question_without_evidence_skips_the_llm(client, auth, uploaded, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "min_similarity", 0.99)
    body = client.post("/api/ask", json={"question": "zebra quantum spaceship?"}, headers=auth).json()
    assert body["status"] == "not_found"
    assert not [c for c in client.provider.calls if c[0] == "answer"]


def test_ask_with_no_documents(client, auth):
    body = client.post("/api/ask", json={"question": "Who is the assigned project manager?"}, headers=auth).json()
    assert body["status"] == "not_found"


def test_report_generate_revise_and_export(client, auth, uploaded):
    report = client.post("/api/reports", json={"request": "for the steering committee"}, headers=auth).json()
    assert report["version"] == 1
    md = report["markdown"]
    for heading in ("Executive summary", "Key findings", "Risks", "Information gaps", "Recommendations", "Source references"):
        assert heading in md
    assert report["content"]["key_findings"][0]["citations"][0]["verified"]

    revised = client.post(f"/api/reports/{report['id']}/messages", json={"instruction": "Make the summary shorter"}, headers=auth).json()
    assert revised["version"] == 2
    assert revised["content"]["executive_summary"] == "Shorter summary."
    assert [m["role"] for m in revised["messages"]] == ["user", "assistant"]

    docx = client.get(f"/api/reports/{report['id']}/export?format=docx", headers=auth)
    assert docx.status_code == 200 and docx.content[:2] == b"PK"


def test_report_needs_documents(client, auth):
    assert client.post("/api/reports", json={}, headers=auth).status_code == 400


def test_delete_document_cascades(client, auth, uploaded):
    doc_id = uploaded["Document_A"]
    assert client.delete(f"/api/documents/{doc_id}", headers=auth).status_code == 204
    assert client.get(f"/api/documents/{doc_id}", headers=auth).status_code == 404
    assert len(client.get("/api/documents", headers=auth).json()) == 2
