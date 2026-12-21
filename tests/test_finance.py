"""Finance engine: formula evaluation, Excel check, scenario detection, growth with missing data."""

import pytest

from app.finance.engine import analyse_table, analyse_workbook, find_scenarios, verify
from app.finance.formula import FormulaError, Unsupported, Workbook, parse


def wb(cells, sheet="S"):
    return Workbook({sheet: {k: ({"f": v, "v": None} if isinstance(v, str) and v.startswith("=") else {"f": None, "v": v})
                             for k, v in cells.items()}})


@pytest.mark.parametrize("formula,expected", [
    ("=1+2*3", 7), ("=(1+2)*3", 9), ("=2^3^2", 512), ("=-2^2", 4), ("=10/4", 2.5), ("=50%", 0.5),
    ("=SUM(A1:A3)", 6), ("=AVERAGE(A1:A3)", 2), ("=MAX(A1:A3)-MIN(A1:A3)", 2), ("=ROUND(2.345, 2)", 2.35),
    ("=IF(A1>0, \"yes\", \"no\")", "yes"), ("=CHOOSE(2, 10, 20, 30)", 20), ("=\"a\"&\"b\"", "ab"),
    ("=IFERROR(1/0, -1)", -1), ("=SUMPRODUCT(A1:A3, A1:A3)", 14), ("=COUNT(A1:A4)", 3), ("=$A$1+A2", 3),
])
def test_formulas(formula, expected):
    book = wb({"A1": 1, "A2": 2, "A3": 3, "B1": formula})
    assert book.value("S", "B1") == pytest.approx(expected) if not isinstance(expected, str) else book.value("S", "B1") == expected


def test_cross_sheet_references_and_blanks():
    book = Workbook({"Inputs": {"A1": {"f": None, "v": 5}},
                     "My sheet": {"B1": {"f": "=Inputs!A1*2+'My sheet'!C9", "v": None}}})
    assert book.value("My sheet", "B1") == 10
    assert ("My sheet", "C9") in book.blanks_read  # blank read as 0, and recorded


def test_errors_are_reported_not_guessed():
    with pytest.raises(Unsupported):
        wb({"A1": "=XLOOKUP(1, B1:B2, C1:C2)"}).value("S", "A1")
    with pytest.raises(FormulaError, match="Circular"):
        wb({"A1": "=A2", "A2": "=A1"}).value("S", "A1")
    with pytest.raises(FormulaError, match="DIV/0"):
        wb({"A1": "=1/0"}).value("S", "A1")
    with pytest.raises(FormulaError):
        parse("=SUM(1,")


def model():
    """A model like a typical forecast: inputs sheet with a CHOOSE scenario switch."""
    inputs = {"A1": "Scenario (1 low / 2 mid / 3 high)", "B1": 2, "A3": "Low", "B3": 0.5, "A4": "Mid", "B4": 1,
              "A5": "High", "B5": 1.5, "A6": "Active factor", "B6": "=CHOOSE(Model!B2,B3,B4,B5)"}
    sheet = {"A1": "Metric", "B1": 2030, "C1": 2031, "A2": "Linked scenario", "B2": "=Inputs!B1",
             "A3": "Units", "B3": 100, "C3": 200, "A4": "Units after factor", "B4": "=B3*Inputs!$B$6",
             "C4": "=C3*Inputs!$B$6", "A5": "Revenue", "B5": "=B4*10", "C5": "=C4*10"}
    cached = {"Model!B2": 2, "Inputs!B6": 1, "Model!B4": 100, "Model!C4": 200, "Model!B5": 1000, "Model!C5": 2000}

    def cells(name, d):
        out = {}
        for k, v in d.items():
            f = v if isinstance(v, str) and v.startswith("=") else None
            out[k] = {"f": f, "v": cached.get(f"{name}!{k}") if f else v}
        return out

    return {"type": "xlsx", "sheets": [{"name": "Inputs", "cells": cells("Inputs", inputs)},
                                       {"name": "Model", "cells": cells("Model", sheet)}]}


def test_check_against_excel_and_find_scenarios():
    structured = model()
    book = Workbook.from_structured(structured)
    check = verify(book)
    assert check["ok"] and check["checked"] == check["matched"] == 6

    switches = find_scenarios(book)
    assert len(switches) == 1
    sw = switches[0]
    # The switch is the input cell behind the =Inputs!B1 link, named from the labels around it.
    assert sw["cell"] == "Inputs!B1" and sw["label"].startswith("Scenario") and sw["current"] == 2
    assert [o["name"] for o in sw["options"]] == ["Low", "Mid", "High"]


def test_scenarios_are_recalculated():
    result = analyse_workbook(model())
    runs = {r["scenario"]: {row["label"]: row for row in r["rows"]} for r in result["runs"]}
    assert runs["Low"]["Revenue"]["values"] == [500, 1000]
    assert runs["Mid"]["Revenue"]["values"] == [1000, 2000]
    assert runs["High"]["Revenue"]["values"] == [1500, 3000]
    assert runs["Mid"]["Revenue"]["headers"] == ["2030", "2031"] and runs["Mid"]["Revenue"]["ref"] == "Model!B5:C5"
    assert [r["is_saved_case"] for r in result["runs"]] == [False, True, False]


def test_mismatch_with_excel_is_reported():
    structured = model()
    structured["sheets"][1]["cells"]["B5"]["v"] = 999  # Excel saved a different result
    check = analyse_workbook(structured)["check"]
    assert not check["ok"] and check["mismatches"][0] == {"cell": "Model!B5", "excel": 999, "engine": 1000}


def test_growth_and_cagr_with_a_missing_value():
    table = {"columns": ["year", "visits", "spend", "note"],
             "rows": [[2020, 100, 10, "x"], [2021, 110, None, "x"], [2022, 121, 12.1, "x"]], "missing": []}
    result = analyse_table(table)
    visits, spend = result["series"]
    assert [s["column"] for s in result["series"]] == ["visits", "spend"]  # text column ignored
    assert visits["cagr"] == pytest.approx(0.10) and visits["periods"] == 2
    assert [g["growth"] for g in visits["growth"]] == pytest.approx([0.10, 0.10])
    assert spend["missing"] == [2021] and spend["cagr"] == pytest.approx(0.1)  # 10 -> 12.1 over 2 years
    assert [g["growth"] for g in spend["growth"]] == [None, None]  # never computed across the gap
    assert "not used or filled in" in spend["basis"]


def test_finance_api_and_calculation_sources_in_answers(client, auth, tmp_path):
    from tests.conftest import upload
    from tests.test_tabular import workbook_bytes

    path = tmp_path / "Revenue_Model.xlsx"
    path.write_bytes(workbook_bytes())
    upload(client, auth, path)
    result = client.get("/api/finance", headers=auth).json()
    assert result[0]["type"] == "xlsx" and result[0]["check"]["ok"]

    calls = len(client.provider.calls)
    client.post("/api/ask", json={"question": "What is the revenue forecast?"}, headers=auth)
    prompt = next(p for task, p in client.provider.calls[calls:] if task == "answer")
    assert "[C1]" in prompt and "Finance engine" in prompt and "formulas reproduce the values saved by Excel" in prompt


def test_answer_citing_a_calculation_source_is_verified(client, auth, tmp_path):
    """Regression: a citation of a C source (no stored quote) must be checked, not crash."""
    from tests.conftest import upload
    from tests.test_tabular import workbook_bytes

    path = tmp_path / "Scenario_Model.xlsx"
    path.write_bytes(workbook_bytes())
    upload(client, auth, path)
    response = client.post("/api/ask", json={"question": "What is revenue in the downside forecast?"}, headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "answered"
    calc = [c for c in body["citations"] if c["kind"] == "calc"]
    assert calc and calc[0]["verified"] and calc[0]["source_id"].startswith("C")
