"""Replace, reindex, download and delete documents."""

from app import db, jobs
from tests.conftest import SAMPLES, finish, upload

PROPOSAL = SAMPLES / "Document_A_Original_Project_Proposal.docx"
RISKS = SAMPLES / "Document_C_Project_Risk_Register.pdf"


def counts(doc_id):
    with db.connection() as conn:
        return conn.execute(
            "SELECT (SELECT count(*) FROM chunks WHERE document_id = %(d)s) AS chunks, "
            "(SELECT count(*) FROM facts WHERE document_id = %(d)s) AS facts", {"d": doc_id}
        ).fetchone()


def test_original_file_is_kept_and_downloadable(client, auth):
    doc_id = upload(client, auth, RISKS)
    response = client.get(f"/api/documents/{doc_id}/file", headers=auth)
    assert response.status_code == 200 and response.content == RISKS.read_bytes()
    assert response.headers["content-type"] == "application/pdf"
    assert "Document_C_Project_Risk_Register.pdf" in response.headers["content-disposition"]
    assert client.get("/api/documents", headers=auth).json()[0]["has_original"] is True


def test_reindex_rebuilds_in_place_and_keeps_the_id(client, auth, monkeypatch):
    doc_id = upload(client, auth, RISKS)
    before = counts(doc_id)
    with db.connection() as conn:
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))  # simulate a stale index
    job = finish(client, auth, client.post(f"/api/documents/{doc_id}/reindex", headers=auth))
    assert job["status"] == "succeeded" and job["result"]["document_id"] == doc_id
    assert counts(doc_id) == before
    docs = client.get("/api/documents", headers=auth).json()
    assert [d["id"] for d in docs] == [doc_id]


def test_reindex_all_skips_documents_without_original(client, auth):
    keep = upload(client, auth, RISKS)
    old = upload(client, auth, PROPOSAL)
    with db.connection() as conn:
        conn.execute("DELETE FROM document_files WHERE document_id = %s", (old,))  # uploaded before this feature
    result = client.post("/api/documents/reindex", headers=auth).json()
    assert [j["payload"]["document_id"] for j in result["queued"]] == [keep]
    assert result["skipped"][0]["id"] == old and "Upload it again" in result["skipped"][0]["reason"]
    assert client.post(f"/api/documents/{keep}/reindex", headers=auth).status_code == 409  # already queued
    jobs.run_pending()
    kinds = [j["kind"] for j in client.get("/api/jobs", headers=auth).json()]
    assert kinds[0] == "analyze"  # the analysis runs after the reindex jobs
    assert client.post(f"/api/documents/{old}/reindex", headers=auth).status_code == 409


def test_cancelled_reindex_keeps_the_previous_index(client, auth, monkeypatch):
    from app.ingestion import pipeline

    doc_id = upload(client, auth, RISKS)
    before = counts(doc_id)
    job = client.post(f"/api/documents/{doc_id}/reindex", headers=auth).json()
    original = pipeline.profile_document

    def cancel_midway(doc, filename):
        client.post(f"/api/jobs/{job['id']}/cancel", headers=auth)
        return original(doc, filename)

    monkeypatch.setattr(pipeline, "profile_document", cancel_midway)
    jobs.run_pending()
    assert client.get(f"/api/jobs/{job['id']}", headers=auth).json()["status"] == "cancelled"
    assert counts(doc_id) == before


def test_replace_keeps_old_version_as_superseded_history(client, auth, tmp_path):
    old_id = upload(client, auth, RISKS)
    new_file = tmp_path / "Document_C_Project_Risk_Register_v3.pdf"
    new_file.write_bytes(RISKS.read_bytes().replace(b"%%EOF", b"\n% revised copy\n%%EOF"))

    same = client.post(f"/api/documents?replaces={old_id}", files={"file": (RISKS.name, RISKS.read_bytes())}, headers=auth)
    assert same.status_code == 409 and "identical" in same.json()["detail"]

    response = client.post(f"/api/documents?replaces={old_id}",
                           files={"file": (new_file.name, new_file.read_bytes())}, headers=auth)
    job = finish(client, auth, response)
    assert job["status"] == "succeeded" and job["label"].startswith("Replace with")
    new_id = job["result"]["document_id"]

    docs = client.get("/api/documents", headers=auth).json()
    assert [d["id"] for d in docs] == [new_id, old_id]  # the old version ranks last
    assert docs[1]["superseded_by"] == docs[0]["title"]
    relations = client.get("/api/analysis", headers=auth).json()["relationships"]
    assert any(r["origin"] == "user" and r["relation"] == "supersedes" for r in relations)

    assert client.post("/api/documents?replaces=not-a-uuid", files={"file": (new_file.name, b"%PDF-1.4")},
                       headers=auth).status_code == 404


def test_delete_removes_everything(client, auth):
    doc_id = upload(client, auth, RISKS)
    assert client.delete(f"/api/documents/{doc_id}", headers=auth).status_code == 204
    assert counts(doc_id) == {"chunks": 0, "facts": 0}
    assert client.get(f"/api/documents/{doc_id}/file", headers=auth).status_code == 404
    assert client.post(f"/api/documents/{doc_id}/reindex", headers=auth).status_code == 404


def test_lifecycle_actions_need_editor_and_same_workspace(client, auth):
    from tests.conftest import signup

    doc_id = upload(client, auth, RISKS)
    other = signup(client, "other@example.com")
    assert client.get(f"/api/documents/{doc_id}/file", headers=other).status_code == 404
    assert client.post(f"/api/documents/{doc_id}/reindex", headers=other).status_code == 404
    assert client.post(f"/api/documents?replaces={doc_id}", files={"file": (RISKS.name, RISKS.read_bytes())},
                       headers=other).status_code == 404

    signup(client, "viewer@example.com")
    client.post("/api/workspaces/members", json={"email": "viewer@example.com", "role": "viewer"}, headers=auth)
    login = client.post("/api/auth/login", json={"email": "viewer@example.com", "password": "correct-horse-1"}).json()
    viewer = {"Authorization": f"Bearer {login['token']}", "X-Workspace-Id": auth["X-Workspace-Id"]}
    assert client.get(f"/api/documents/{doc_id}/file", headers=viewer).status_code == 200
    assert client.post(f"/api/documents/{doc_id}/reindex", headers=viewer).status_code == 403
    assert client.post("/api/documents/reindex", headers=viewer).status_code == 403
