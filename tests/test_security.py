"""Authentication, roles, workspace isolation and upload validation."""

from app.auth import hash_password, verify_password
from app.ingestion.validation import UploadRejected, safe_filename, validate_upload
from tests.conftest import SAMPLES, signup

import pytest

PDF = SAMPLES / "Document_C_Project_Risk_Register.pdf"


def test_passwords_are_hashed_and_verified():
    stored = hash_password("correct-horse-1")
    assert "correct-horse-1" not in stored
    assert verify_password("correct-horse-1", stored)
    assert not verify_password("wrong-password", stored)


def test_requests_without_a_valid_session_are_rejected(client, auth):
    assert client.get("/api/documents").status_code == 401
    bad = {"Authorization": "Bearer not-a-real-token", "X-Workspace-Id": auth["X-Workspace-Id"]}
    assert client.get("/api/documents", headers=bad).status_code == 401
    no_workspace = {"Authorization": auth["Authorization"]}
    assert client.get("/api/documents", headers=no_workspace).status_code == 400


def test_login_and_duplicate_registration(client):
    signup(client, "a@example.com")
    assert client.post("/api/auth/register", json={"email": "A@example.com", "name": "A", "password": "another-pass"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "a@example.com", "password": "wrong-pass"}).status_code == 401
    ok = client.post("/api/auth/login", json={"email": "a@example.com", "password": "correct-horse-1"})
    assert ok.status_code == 200 and ok.json()["token"]


def test_workspaces_are_isolated(client, auth, uploaded):
    other = signup(client, "intruder@example.com")
    doc_id = uploaded["Document_C"]
    # The other user's own workspace is empty and cannot see or touch the owner's document.
    assert client.get("/api/documents", headers=other).json() == []
    assert client.get(f"/api/documents/{doc_id}", headers=other).status_code == 404
    assert client.delete(f"/api/documents/{doc_id}", headers=other).status_code == 404
    answer = client.post("/api/ask", json={"question": "What is the approved budget?"}, headers=other).json()
    assert answer["status"] == "not_found" and answer["sources"] == []
    # Pointing the header at the owner's workspace is refused: not a member.
    forged = {**other, "X-Workspace-Id": auth["X-Workspace-Id"]}
    assert client.get("/api/documents", headers=forged).status_code == 404
    assert client.get(f"/api/documents/{doc_id}", headers=auth).status_code == 200


def test_reports_are_isolated(client, auth, uploaded):
    report = client.post("/api/reports", json={}, headers=auth).json()
    other = signup(client, "intruder@example.com")
    assert client.get(f"/api/reports/{report['id']}", headers=other).status_code == 404
    assert client.get(f"/api/reports/{report['id']}/export?format=docx", headers=other).status_code == 404
    assert client.get("/api/reports", headers=other).json() == []


def test_roles_limit_what_members_can_do(client, auth, uploaded):
    viewer = signup(client, "viewer@example.com")
    added = client.post("/api/workspaces/members", json={"email": "viewer@example.com", "role": "viewer"}, headers=auth)
    assert added.status_code == 201
    as_viewer = {**viewer, "X-Workspace-Id": auth["X-Workspace-Id"]}
    # Viewers can read and ask ...
    assert len(client.get("/api/documents", headers=as_viewer).json()) == 3
    assert client.post("/api/ask", json={"question": "approved budget?"}, headers=as_viewer).status_code == 200
    # ... but cannot change documents, create reports or manage members.
    assert client.post("/api/documents", files={"file": (PDF.name, PDF.read_bytes())}, headers=as_viewer).status_code == 403
    assert client.delete(f"/api/documents/{uploaded['Document_C']}", headers=as_viewer).status_code == 403
    assert client.post("/api/reports", json={}, headers=as_viewer).status_code == 403
    assert client.post("/api/workspaces/members", json={"email": "x@example.com", "role": "owner"}, headers=as_viewer).status_code == 403


def test_same_file_can_live_in_two_workspaces(client, auth):
    other = signup(client, "second@example.com")
    for headers in (auth, other):
        assert client.post("/api/documents", files={"file": (PDF.name, PDF.read_bytes())}, headers=headers).status_code == 201


@pytest.mark.parametrize(
    "name,data,status",
    [
        ("script.exe", b"MZ\x90\x00", 415),
        ("fake.pdf", b"<html>not a pdf</html>", 415),
        ("fake.docx", b"%PDF-1.4 renamed", 415),
        ("empty.pdf", b"", 400),
    ],
)
def test_upload_validation_rejects_bad_files(name, data, status):
    with pytest.raises(UploadRejected) as err:
        validate_upload(name, data)
    assert err.value.status == status


def test_file_names_are_sanitised():
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\Users\\x\\report.pdf") == "report.pdf"
    assert safe_filename("bad\x00name.pdf") == "badname.pdf"
