"""Workspace analysis: supersession, conflicts and gaps, all with verified quotes."""

from app import jobs
from app.rag.retrieve import document_register


def analysis(client, auth):
    return client.get("/api/analysis", headers=auth).json()


def test_analysis_runs_after_uploads_and_drops_unverified_evidence(client, auth, uploaded):
    result = analysis(client, auth)
    assert result["pending_job"] is None and result["document_count"] == 3

    # Only the relationship whose quote is really in the source document survives.
    assert len(result["relationships"]) == 1
    rel = result["relationships"][0]
    assert rel["relation"] == "supersedes"
    assert rel["source"]["title"].startswith("Document B") and rel["target"]["title"].startswith("Document A")

    # The invented conflict loses a value and is dropped; the budget conflict is kept.
    assert [c["topic"] for c in result["conflicts"]] == ["Total budget"]
    budget = result["conflicts"][0]
    assert {v["value"] for v in budget["values"]} == {"AUD 2,450,000", "AUD 2,980,000"}
    assert budget["applies"]["title"].startswith("Document B")

    items = {g["item"]: g for g in result["gaps"]}
    assert set(items) == {"Insurance", "Funding source"}  # the gap with an invented quote is dropped
    assert items["Insurance"]["basis"] == "stated_open" and items["Insurance"]["document"]["title"].startswith("Document C")
    assert items["Funding source"]["basis"] == "not_stated"


def test_superseded_document_ranks_last_and_is_marked(client, auth, uploaded):
    register = document_register(auth["X-Workspace-Id"])
    assert register[-1]["filename"] == "Document_A_Original_Project_Proposal.docx"
    assert register[-1]["superseded_by"].startswith("Document B")
    listed = client.get("/api/documents", headers=auth).json()
    assert listed[-1]["superseded_by"] and listed[-1]["rank"] == 3

    prompt_register = [c for c in client.provider.calls if c[0] == "answer"]
    client.post("/api/ask", json={"question": "What is the budget?"}, headers=auth)
    answer_prompt = [c for c in client.provider.calls if c[0] == "answer"][len(prompt_register)][1]
    assert 'SUPERSEDED BY "Document B' in answer_prompt


def test_deleting_a_document_queues_a_new_analysis(client, auth, uploaded):
    assert client.delete(f"/api/documents/{uploaded['Document_B']}", headers=auth).status_code == 204
    assert analysis(client, auth)["pending_job"]["status"] == "queued"
    jobs.run_pending()
    result = analysis(client, auth)
    assert result["relationships"] == [] and result["conflicts"] == []  # the related document is gone
    assert result["document_count"] == 2


def test_only_one_analysis_waits_at_a_time(client, auth, uploaded):
    assert client.post("/api/analysis", headers=auth).status_code == 202
    assert client.post("/api/analysis", headers=auth).status_code == 409


def test_analysis_is_isolated(client, auth, uploaded):
    from tests.conftest import signup

    other = signup(client, "other@example.com")
    result = analysis(client, other)
    assert result["relationships"] == [] and result["conflicts"] == [] and result["gaps"] == []
