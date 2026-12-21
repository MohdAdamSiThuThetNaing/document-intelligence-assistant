"""Advanced retrieval: metadata filters, reranking, conversations and exact citation ranges."""

from app.config import get_settings
from app.rag.grounding import precise_ref
from app.rag.rerank import heuristic_score, rerank_heuristic
from app.rag.retrieve import Filters, search_chunks
from tests.conftest import signup


def ask(client, auth, question, **extra):
    response = client.post("/api/ask", json={"question": question, **extra}, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def test_filters_by_type_document_and_superseded(client, auth, uploaded):
    ws = auth["X-Workspace-Id"]
    risk_only = search_chunks("budget risks schedule", ws, filters=Filters(doc_roles=["risk_register"]))
    assert risk_only and {r["doc_role"] for r in risk_only} == {"risk_register"}

    one_doc = search_chunks("budget", ws, filters=Filters(document_ids=[uploaded["Document_A"]]))
    assert {str(r["document_id"]) for r in one_doc} == {uploaded["Document_A"]}

    # The analysis marks the proposal (Document A) as superseded by the approved update.
    everything = {str(r["document_id"]) for r in search_chunks("project budget", ws)}
    current = {str(r["document_id"]) for r in search_chunks("project budget", ws, filters=Filters(include_superseded=False))}
    assert uploaded["Document_A"] in everything and uploaded["Document_A"] not in current

    body = ask(client, auth, "What is the budget?", filters={"doc_roles": ["risk_register"]})
    assert {s["doc_role"] for s in body["sources"] if s["kind"] == "chunk"} <= {"risk_register"}
    assert body["filters"]["doc_roles"] == ["risk_register"]


def test_heuristic_reranking_features():
    base = {"document_id": "d1", "similarity": 0.5, "status": "proposed", "section": "Budget", "content": "x"}
    year = heuristic_score("visitors in 2024", {**base, "content": "Visitors 2024: 99,000"})
    other = heuristic_score("visitors in 2024", {**base, "content": "Visitors 2023: 90,000"})
    assert year["features"]["exact"] == 1 and year["rerank_score"] > other["rerank_score"]

    approved = heuristic_score("budget", {**base, "status": "approved"})
    superseded = heuristic_score("budget", {**base, "effective_status": "superseded"})
    assert approved["rerank_score"] > superseded["rerank_score"]

    rows = [{**base, "document_id": "a"}, {**base, "document_id": "b"}]
    assert rerank_heuristic("budget", rows, focus_documents={"b"})[0]["document_id"] == "b"


def test_llm_reranker_drops_irrelevant_passages(client, auth, uploaded, monkeypatch):
    monkeypatch.setattr(get_settings(), "reranker", "llm")
    rows = search_chunks("What is the approved budget?", auth["X-Workspace-Id"])
    assert rows and all("budget" in r["content"].lower() for r in rows)
    assert all(r["llm_relevance"] == 3 for r in rows)
    assert any(c[0] == "rerank" for c in client.provider.calls)


def test_follow_up_questions_use_the_conversation(client, auth, uploaded):
    first = ask(client, auth, "What is the approved project budget?")
    assert first["conversation_id"] and first["standalone_question"] is None
    calls = len(client.provider.calls)

    follow = ask(client, auth, "And who is the project manager?", conversation_id=first["conversation_id"])
    assert follow["conversation_id"] == first["conversation_id"]
    assert follow["standalone_question"] == "What is the approved project budget? (And who is the project manager?)"
    answer_prompt = next(p for task, p in client.provider.calls[calls:] if task == "answer")
    assert "CONVERSATION SO FAR" in answer_prompt and "Q: What is the approved project budget?" in answer_prompt

    turns = client.get(f"/api/conversations/{first['conversation_id']}", headers=auth).json()["turns"]
    assert [t["question"] for t in turns] == ["What is the approved project budget?", "And who is the project manager?"]
    assert client.get("/api/conversations", headers=auth).json()[0]["turns"] == 2


def test_standalone_questions_are_not_rewritten(client, auth, uploaded):
    first = ask(client, auth, "What is the approved project budget?")
    calls = len(client.provider.calls)
    ask(client, auth, "Who has been appointed as the project manager of the health hub project?",
        conversation_id=first["conversation_id"])
    assert not [c for c in client.provider.calls[calls:] if c[0] == "rewrite"]


def test_conversations_are_private(client, auth, uploaded):
    first = ask(client, auth, "What is the approved project budget?")
    other = signup(client, "other@example.com")
    assert client.get(f"/api/conversations/{first['conversation_id']}", headers=other).status_code == 404
    response = client.post("/api/ask", json={"question": "and the schedule?", "conversation_id": first["conversation_id"]},
                           headers=other)
    assert response.status_code == 404
    assert client.get("/api/conversations", headers=other).json() == []


def test_precise_reference_of_a_quote():
    passage = ("Sheet Forecast: Five-year forecast\n"
               "Total revenue (AUD) [Forecast!B14:G14]: 2029 = 3,700,000; 2030 = 3,980,000\n"
               "Operating surplus (AUD) [Forecast!B19:G19]: 2029 = 1,100,000; 2030 = 1,280,000")
    assert precise_ref("Operating surplus (AUD) [Forecast!B19:G19]: 2029 = 1,100,000", passage) == "Forecast!B19:G19"
    assert precise_ref("2029 = 1,100,000; 2030 = 1,280,000", passage) == "Forecast!B19:G19"
    assert precise_ref("2029 =", passage) is None  # matches several lines: keep the passage range
    csv = "Row 3 (year 2023): visits = 120\nRow 4 (year 2024): visits = 130; avg_spend = (blank: value missing)"
    assert precise_ref("avg_spend = (blank: value missing)", csv) == "row 4"
