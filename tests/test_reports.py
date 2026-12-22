"""Feasibility report: sections, charts from the finance engine, scoped edits, versions, exports."""

import io
import json

import docx
import pytest

from app import reports
from app.report_export import chart_png
from tests.conftest import finish, make_report, signup, upload


def scenario_workbook() -> bytes:
    """A model with a scenario switch (CHOOSE on Inputs!B1), like the assignment's financial model."""
    from openpyxl import Workbook

    wb = Workbook()
    inputs = wb.active
    inputs.title = "Inputs"
    inputs["A1"], inputs["B1"] = "Scenario (1 low / 2 base / 3 high)", 2
    inputs["A2"], inputs["B2"], inputs["C2"], inputs["D2"] = "Visits", 80000, 100000, 120000
    fc = wb.create_sheet("Forecast")
    fc["A1"], fc["B1"], fc["C1"], fc["D1"] = "Year", 2029, 2030, 2031
    fc["A2"] = "Projected visits"
    fc["A3"] = "Operating surplus"
    fc["A4"] = "Yield per visit"
    fc["A5"] = "Cumulative operating surplus"
    for i, col in enumerate("BCD"):
        fc[f"{col}2"] = f"=CHOOSE(Inputs!$B$1,Inputs!$B$2,Inputs!$C$2,Inputs!$D$2)*(1+0.1*{i})"
        fc[f"{col}3"] = f"={col}2*10-500000"
        fc[f"{col}4"] = 10
        fc[f"{col}5"] = f"={col}3" if col == "B" else f"={chr(ord(col) - 1)}5+{col}3"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()

CSV = b"year,total_visits,visitor_spend\n2022,82000,4.1\n2023,90000,\n2024,99000,5.0\n2025,107000,5.4\n2026,115000,5.9\n"


@pytest.fixture
def report(client, auth, uploaded, tmp_path):
    model = tmp_path / "Scenario_Model.xlsx"
    model.write_bytes(scenario_workbook())
    upload(client, auth, model)
    visits = tmp_path / "Historical_Visitors.csv"
    visits.write_bytes(CSV)
    upload(client, auth, visits)
    return make_report(client, auth, "for the steering committee")


def revise(client, auth, report_id, instruction, section=None):
    job = finish(client, auth, client.post(f"/api/reports/{report_id}/messages",
                                           json={"instruction": instruction, "section": section}, headers=auth))
    assert job["status"] == "succeeded", job
    return job["result"], client.get(f"/api/reports/{report_id}", headers=auth).json()


def test_report_has_every_required_section(report):
    assert report["format"] == 2 and report["version"] == 1
    titles = [s["title"] for s in report["content"]["sections"]]
    assert titles == ["Executive summary", "Project background and scope", "Research findings", "Historical visitor analysis",
                      "Financial feasibility analysis", "Scenario comparisons", "Risk assessment",
                      "Technical and compliance considerations", "Recommendations"]
    assert report["title"] == "Riverside Community Health Hub - Feasibility assessment"
    for s in report["content"]["sections"]:
        assert s["citations"] and s["citations"][0]["verified"], s["key"]
    for heading in ("## 1. Executive summary", "## 6. Scenario comparisons", "## References", "Key risks"):
        assert heading in report["markdown"]
    groups = {r["group"] for r in report["references"]}
    assert {"Project documents", "Calculations (finance engine)"} <= groups


def test_charts_and_tables_come_from_the_finance_engine(report):
    sections = {s["key"]: s for s in report["content"]["sections"]}
    scen = sections["scenarios"]["visuals"]
    ids = [v["id"] for v in scen]
    assert "invented-chart" not in ids  # the model cannot invent a chart
    chart = next(v for v in scen if v["id"].startswith("scen-"))
    assert chart["kind"] == "chart" and len(chart["series"]) == 3  # downside, base, upside recalculated
    assert any(v["kind"] == "table" for v in scen)  # totals by scenario added
    assert chart["source_id"].startswith("C") and chart["filename"] == "Scenario_Model.xlsx"
    # The historical section gets the data-table charts even though the model chose none.
    hist = sections["historical"]["visuals"]
    line = next(v for v in hist if v["kind"] == "chart" and v["title"].startswith("Total visits"))
    assert line["labels"] == ["2022", "2023", "2024", "2025", "2026"] and line["series"][0]["values"][0] == 82000
    spend = next(v for v in hist if v["kind"] == "chart" and v["title"].startswith("Visitor spend"))
    assert spend["series"][0]["values"][1] is None  # missing year stays missing
    table = next(v for v in hist if v["kind"] == "table")
    assert table["rows"][-1][0] == "CAGR" and table["rows"][-1][1] == "8.82%"
    assert chart_png(chart)[:4] == b"\x89PNG" and chart_png(spend)[:4] == b"\x89PNG"


def test_edit_changes_only_the_requested_section(client, auth, report):
    before = {s["key"]: s for s in report["content"]["sections"]}
    result, after = revise(client, auth, report["id"], "Rewrite the executive summary for senior management")
    assert result["changed"] == ["executive_summary"] and after["version"] == 2
    sections = {s["key"]: s for s in after["content"]["sections"]}
    assert sections["executive_summary"]["body"].startswith("Revised for: Rewrite the executive summary")
    assert sections["executive_summary"]["changed_in"] == 2
    for key in reports.SECTION_KEYS:
        if key != "executive_summary":
            assert json.dumps(sections[key], sort_keys=True) == json.dumps(before[key], sort_keys=True), key
    assert "other 8 sections are unchanged" in after["messages"][-1]["content"]


def test_edit_targets_a_named_section_and_keeps_its_charts(client, auth, report):
    before = {s["key"]: s for s in report["content"]["sections"]}
    result, after = revise(client, auth, report["id"], "Add a comparison chart", section="scenarios")
    assert result["changed"] == ["scenarios"]
    scen = next(s for s in after["content"]["sections"] if s["key"] == "scenarios")
    assert scen["visuals"][0]["id"] == before["scenarios"]["visuals"][0]["id"] and scen["visuals"][0]["chart_type"] == "line"
    assert scen["changed_in"] == 2
    # Existing source ids keep pointing at the same evidence after the pool is refreshed.
    old = {s["source_id"]: s["text"] for s in report["sources"]}
    new = {s["source_id"]: s["text"] for s in after["sources"]}
    assert all(new[k] == v for k, v in old.items())


def test_unclear_request_fails_without_a_new_version(client, auth, report):
    job = finish(client, auth, client.post(f"/api/reports/{report['id']}/messages", json={"instruction": "Make it nicer"}, headers=auth))
    assert job["status"] == "failed" and "which section" in job["error"]
    assert client.get(f"/api/reports/{report['id']}", headers=auth).json()["version"] == 1


def test_versions_manual_edit_and_restore(client, auth, report):
    rid = report["id"]
    edited = client.put(f"/api/reports/{rid}/sections/risks", json={"body": "My own risk text [S1] and [S999]."}, headers=auth)
    assert edited.status_code == 200, edited.text
    risks = next(s for s in edited.json()["content"]["sections"] if s["key"] == "risks")
    assert risks["body"].startswith("My own risk text") and risks["unknown_refs"] == ["S999"]
    assert client.put(f"/api/reports/{rid}/sections/nope", json={"body": "x"}, headers=auth).status_code == 400

    versions = client.get(f"/api/reports/{rid}/versions", headers=auth).json()
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[0]["changed_sections"] == ["risks"] and versions[1]["instruction"] == "Generated"
    v1 = client.get(f"/api/reports/{rid}/versions/1", headers=auth).json()
    assert next(s for s in v1["content"]["sections"] if s["key"] == "risks")["body"] != risks["body"]

    restored = client.post(f"/api/reports/{rid}/versions/1/restore", headers=auth).json()
    assert restored["version"] == 3
    assert next(s for s in restored["content"]["sections"] if s["key"] == "risks")["body"] == \
        next(s for s in v1["content"]["sections"] if s["key"] == "risks")["body"]
    assert client.get(f"/api/reports/{rid}/versions", headers=auth).json()[0]["changed_sections"] == ["risks"]


def test_exports(client, auth, report):
    rid = report["id"]
    pdf = client.get(f"/api/reports/{rid}/export?format=pdf", headers=auth)
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-" and len(pdf.content) > 20000  # charts embedded
    assert "_v1.pdf" in pdf.headers["content-disposition"]
    word = client.get(f"/api/reports/{rid}/export?format=docx", headers=auth)
    assert word.status_code == 200 and word.content[:2] == b"PK"
    document = docx.Document(io.BytesIO(word.content))
    text = "\n".join(p.text for p in document.paragraphs)
    for heading in ("1. Executive summary", "9. Recommendations", "10. References", "Figure 1."):
        assert heading in text
    assert document.inline_shapes and document.tables  # charts and tables
    md = client.get(f"/api/reports/{rid}/export?format=md&version=1", headers=auth)
    assert md.status_code == 200 and md.text.startswith("# Riverside")
    assert client.get(f"/api/reports/{rid}/export?format=exe", headers=auth).status_code == 400


def test_report_permissions_and_isolation(client, auth, report):
    rid = report["id"]
    other = signup(client, "other@example.com")
    for url in (f"/api/reports/{rid}", f"/api/reports/{rid}/versions", f"/api/reports/{rid}/versions/1",
                f"/api/reports/{rid}/export?format=pdf"):
        assert client.get(url, headers=other).status_code == 404, url
    assert client.post(f"/api/reports/{rid}/messages", json={"instruction": "Shorten the summary"}, headers=other).status_code == 404
    signup(client, "viewer@example.com")
    client.post("/api/workspaces/members", json={"email": "viewer@example.com", "role": "viewer"}, headers=auth)
    login = client.post("/api/auth/login", json={"email": "viewer@example.com", "password": "correct-horse-1"}).json()
    viewer = {"Authorization": f"Bearer {login['token']}", "X-Workspace-Id": auth["X-Workspace-Id"]}
    assert client.get(f"/api/reports/{rid}/export?format=docx", headers=viewer).status_code == 200
    assert client.post(f"/api/reports/{rid}/messages", json={"instruction": "Shorten the summary"}, headers=viewer).status_code == 403
    assert client.put(f"/api/reports/{rid}/sections/risks", json={"body": "x"}, headers=viewer).status_code == 403
    assert client.post(f"/api/reports/{rid}/versions/1/restore", headers=viewer).status_code == 403


def test_pool_merge_keeps_ids():
    from app.rag.retrieve import Source

    def src(sid, text, kind="chunk"):
        return Source(sid, kind, "d", "Doc", "f", None, None, None, None, None, None, text)

    pool = reports.merge_pool([], [src("S1", "a"), src("S2", "b"), src("C1", "calc", "calc")])
    merged = reports.merge_pool(pool, [src("S1", "b"), src("S2", "new"), src("C1", "calc", "calc"), src("C2", "calc2", "calc")])
    assert [(s.source_id, s.text) for s in merged] == [("S1", "a"), ("S2", "b"), ("C1", "calc"), ("S3", "new"), ("C2", "calc2")]


def test_visuals_once_and_totals_only_for_additive_rows(report):
    sections = {s["key"]: s for s in report["content"]["sections"]}
    shown = [v["id"] for s in report["content"]["sections"] for v in s["visuals"]]
    assert len(shown) == len(set(shown))  # each chart or table appears once
    assert sections["executive_summary"]["visuals"] == [] and sections["recommendations"]["visuals"] == []
    assert not any(v["id"].startswith("line-") for v in sections["research"]["visuals"])  # owned by historical
    assert any(v["id"].startswith("line-") for v in sections["historical"]["visuals"])
    assert any(v["id"].startswith("scen-") for v in sections["scenarios"]["visuals"])
    totals = next(v for v in sections["scenarios"]["visuals"] if v["id"].startswith("totals-"))
    labels = [r[0] for r in totals["rows"]]
    assert any(l.startswith("Projected visits") for l in labels) and any(l.startswith("Operating surplus") for l in labels)
    assert not any(l.startswith(("Yield per visit", "Cumulative")) for l in labels)  # not summed
    assert "###" not in sections["executive_summary"]["body"] and "**Purpose.**" in sections["executive_summary"]["body"]
    assert all(isinstance(s["words"], int) and s["words"] > 0 for s in report["content"]["sections"])


def test_edit_never_changes_visuals_of_other_sections(client, auth, report):
    before = {s["key"]: s for s in report["content"]["sections"]}
    _, after = revise(client, auth, report["id"], "Add a comparison chart", section="financial")
    sections = {s["key"]: s for s in after["content"]["sections"]}
    assert sections["scenarios"]["visuals"] == before["scenarios"]["visuals"]
    shown = [v["id"] for s in after["content"]["sections"] for v in s["visuals"]]
    assert len(shown) == len(set(shown))
