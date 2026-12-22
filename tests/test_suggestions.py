"""Suggested questions come from the workspace; calculation quotes may be reworded; tables are square."""

from app.rag.grounding import figures_in_text
from app.reports import _square
from tests.conftest import finish, upload
from tests.test_reports import CSV, scenario_workbook


def test_no_documents_no_suggestions(client, auth):
    assert client.get("/api/suggestions", headers=auth).json() == []


def test_suggestions_follow_the_documents(client, auth, uploaded, tmp_path):
    finish(client, auth, client.post("/api/analysis", headers=auth))
    before = [s["question"] for s in client.get("/api/suggestions", headers=auth).json()]
    assert before and len(before) <= 6 and len(set(before)) == len(before)
    assert "What is the currently approved budget?" in before            # a document states the budget
    assert any(q.startswith("What changed between") for q in before)     # one document supersedes another
    assert "What are the highest-rated risks and how will they be mitigated?" in before  # a risk register
    assert not any("scenario" in q for q in before)                      # no workbook yet

    model = tmp_path / "Scenario_Model.xlsx"
    model.write_bytes(scenario_workbook())
    upload(client, auth, model)
    visits = tmp_path / "Historical_Visitors.csv"
    visits.write_bytes(CSV)
    upload(client, auth, visits)
    after = client.get("/api/suggestions", headers=auth).json()
    questions = [s["question"] for s in after]
    assert any("scenario for each year" in q and q.startswith("What is the operating surplus") for q in questions)
    assert any("compound annual growth rate of total visits from 2022 to 2026" in q for q in questions)
    assert all(s["basis"] for s in after)


def test_reworded_calculation_quotes():
    engine = "Operating surplus (AUD) [Forecast!C19:G19]: 2029 = 1,100,000; 2030 = 1,280,000; 2033 = 1,820,000"
    assert figures_in_text("surplus of 1,100,000 in 2029 rising to 1,820,000 in 2033", engine)
    assert not figures_in_text("surplus of 1,100,000 in 2029 rising to 1,900,000 in 2033", engine)  # invented figure
    assert not figures_in_text("the operating surplus rises", engine)  # no figures: not enough


def test_text_tables_have_a_cell_per_column():
    t = _square({"title": "Risks", "columns": ["Risk", "Rating", "Owner"], "rows": [["R1", "High"], ["R2", "", "A", "B"]]})
    assert t["rows"] == [["R1", "High", "Not stated"], ["R2", "Not stated", "A; B"]]
