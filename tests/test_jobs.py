"""Background jobs: progress, logs, cancel, automatic and manual retry, crash recovery."""

import pytest

from app import db, jobs
from app.ingestion import pipeline
from app.ingestion.extract import ExtractionError
from tests.conftest import SAMPLES, finish, signup

PDF = SAMPLES / "Document_C_Project_Risk_Register.pdf"


def post_upload(client, headers, path=PDF):
    response = client.post("/api/documents", files={"file": (path.name, path.read_bytes())}, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


def stored_input(job_id):
    with db.connection() as conn:
        return conn.execute("SELECT input IS NOT NULL AS kept FROM jobs WHERE id = %s", (job_id,)).fetchone()["kept"]


def test_upload_runs_in_background_with_progress_and_log(client, auth):
    job = post_upload(client, auth)
    assert job["status"] == "queued" and job["progress"] == 0 and job["kind"] == "ingest"
    assert client.get("/api/documents", headers=auth).json() == []  # nothing until the job runs

    jobs.run_pending()
    done = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert done["status"] == "succeeded" and done["progress"] == 100 and done["attempts"] == 1
    messages = [e["message"] for e in done["events"]]
    assert messages[0] == "Queued." and messages[-1] == "Done."
    assert any("Reading the file" in m for m in messages) and any("Indexing passages" in m for m in messages)
    assert client.get(f"/api/documents/{done['result']['document_id']}", headers=auth).status_code == 200
    assert not stored_input(job["id"])  # the uploaded bytes are dropped once stored
    listed = client.get("/api/jobs", headers=auth).json()
    assert [j["kind"] for j in listed] == ["analyze", "ingest"] and listed[1]["id"] == job["id"]


def test_duplicate_upload_is_refused_while_queued(client, auth):
    post_upload(client, auth)
    again = client.post("/api/documents", files={"file": (PDF.name, PDF.read_bytes())}, headers=auth)
    assert again.status_code == 409


def test_cancel_queued_job(client, auth):
    job = post_upload(client, auth)
    cancelled = client.post(f"/api/jobs/{job['id']}/cancel", headers=auth).json()
    assert cancelled["status"] == "cancelled"
    assert jobs.run_pending() == 0
    assert client.get("/api/documents", headers=auth).json() == []
    assert client.post(f"/api/jobs/{job['id']}/cancel", headers=auth).status_code == 409


def test_cancel_running_job_saves_nothing(client, auth, monkeypatch):
    job = post_upload(client, auth)
    original = pipeline.profile_document

    def cancel_midway(doc, filename):
        assert client.post(f"/api/jobs/{job['id']}/cancel", headers=auth).json()["cancel_requested"]
        return original(doc, filename)

    monkeypatch.setattr(pipeline, "profile_document", cancel_midway)
    jobs.run_pending()
    done = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert done["status"] == "cancelled"
    assert client.get("/api/documents", headers=auth).json() == []
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"] == 0


def test_temporary_error_is_retried_automatically(client, auth, monkeypatch):
    calls = {"n": 0}
    original = client.provider.embed_documents

    def flaky(texts):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("503 model overloaded")
        return original(texts)

    monkeypatch.setattr(client.provider, "embed_documents", flaky)
    job = post_upload(client, auth)
    jobs.run_pending()  # first attempt fails, is re-queued (retry delay is 0 in tests) and succeeds
    done = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert done["status"] == "succeeded" and done["attempts"] == 2
    assert any("Temporary error: 503 model overloaded" in e["message"] for e in done["events"])


def test_gives_up_after_max_attempts(client, auth, monkeypatch):
    def always_down(texts):
        raise RuntimeError("network unreachable")

    monkeypatch.setattr(client.provider, "embed_documents", always_down)
    job = post_upload(client, auth)
    jobs.run_pending()
    done = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert done["status"] == "failed" and done["attempts"] == done["max_attempts"] == 3
    assert "network unreachable" in done["error"]
    assert stored_input(job["id"])  # kept so it can be retried by hand


def test_permanent_error_fails_at_once_and_manual_retry_works(client, auth, monkeypatch):
    def unreadable(filename, data):
        raise ExtractionError("This file is not a readable PDF.")

    monkeypatch.setattr(pipeline, "extract", unreadable)
    job = post_upload(client, auth)
    jobs.run_pending()
    failed = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert failed["status"] == "failed" and failed["attempts"] == 1
    assert failed["error"] == "This file is not a readable PDF."

    monkeypatch.undo()
    assert client.post(f"/api/jobs/{job['id']}/retry", headers=auth).json()["status"] == "queued"
    jobs.run_pending()
    assert client.get(f"/api/jobs/{job['id']}", headers=auth).json()["status"] == "succeeded"
    assert client.post(f"/api/jobs/{job['id']}/retry", headers=auth).status_code == 409


def test_interrupted_job_is_recovered(client, auth):
    job = post_upload(client, auth)
    claimed = jobs.claim(worker="crashed-worker")
    assert str(claimed["id"]) == job["id"]
    # Simulate a crash: the worker stopped sending heartbeats two minutes ago.
    with db.connection() as conn:
        conn.execute("UPDATE jobs SET heartbeat_at = now() - interval '2 minutes' WHERE id = %s", (job["id"],))
    assert jobs.recover_stale(stale_seconds=60) == 1
    recovered = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert recovered["status"] == "queued"
    assert any("server restart or crash" in e["message"] for e in recovered["events"])
    jobs.run_pending()
    done = client.get(f"/api/jobs/{job['id']}", headers=auth).json()
    assert done["status"] == "succeeded" and done["attempts"] == 2


def test_fresh_running_job_is_not_recovered(client, auth):
    post_upload(client, auth)
    jobs.claim(worker="busy-worker")
    assert jobs.recover_stale(stale_seconds=60) == 0


def test_report_runs_as_job(client, auth, uploaded):
    job = finish(client, auth, client.post("/api/reports", json={"request": "risks"}, headers=auth))
    assert job["status"] == "succeeded" and job["label"] == "Report: risks"
    assert any("Wrote Risk assessment" in e["message"] for e in job["events"])
    assert client.get(f"/api/reports/{job['result']['report_id']}", headers=auth).status_code == 200


@pytest.mark.parametrize("action", ["cancel", "retry"])
def test_jobs_are_isolated_and_need_editor_role(client, auth, action):
    job = post_upload(client, auth)
    other = signup(client, "other@example.com")
    assert client.get(f"/api/jobs/{job['id']}", headers=other).status_code == 404
    assert client.post(f"/api/jobs/{job['id']}/{action}", headers=other).status_code == 404
    assert client.get("/api/jobs", headers=other).json() == []

    signup(client, "viewer@example.com")
    client.post("/api/workspaces/members", json={"email": "viewer@example.com", "role": "viewer"}, headers=auth)
    login = client.post("/api/auth/login", json={"email": "viewer@example.com", "password": "correct-horse-1"}).json()
    as_viewer = {"Authorization": f"Bearer {login['token']}", "X-Workspace-Id": auth["X-Workspace-Id"]}
    assert client.get(f"/api/jobs/{job['id']}", headers=as_viewer).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/{action}", headers=as_viewer).status_code == 403
