"""The evaluation harness scoring logic (no server needed)."""

import json

from scripts.evaluate import ROOT, check_case

CASES = {c["id"]: c for c in json.loads((ROOT / "eval" / "assessment_cases.json").read_text())["cases"]}


def answer(status="answered", text="", titles=(), verified=True, conflicts=(), gaps=()):
    return {
        "status": status,
        "answer": text,
        "citations": [{"document_title": t, "verified": verified} for t in titles],
        "conflicts": [{"topic": "budget", "resolution": "", "values": [{"value": v}]} for v in conflicts],
        "information_gaps": list(gaps),
    }


def test_good_budget_answer_passes():
    a = answer(text="The approved budget is AUD 120,000 [S1].", titles=["Approved Project Update"], conflicts=["AUD 100,000"])
    assert all(ok for _, ok, _ in check_case(CASES["approved_budget"], a))


def test_wrong_value_and_missing_conflict_fail():
    a = answer(text="The budget is AUD 100,000.", titles=["Original Project Proposal"])
    failed = {name for name, ok, _ in check_case(CASES["approved_budget"], a) if not ok}
    assert failed == {"content", "sources", "conflict"}


def test_unverified_citation_fails_grounding():
    a = answer(text="AUD 120,000", titles=["Approved Project Update"], verified=False, conflicts=["x"])
    failed = {name for name, ok, _ in check_case(CASES["approved_budget"], a) if not ok}
    assert failed == {"grounding"}


def test_missing_project_manager_must_be_reported_as_unavailable():
    good = answer(status="not_found", text="The documents do not name a project manager.")
    assert all(ok for _, ok, _ in check_case(CASES["project_manager_not_stated"], good))
    invented = answer(status="answered", text="The project manager is John Smith.", titles=["Original Project Proposal"])
    assert not all(ok for _, ok, _ in check_case(CASES["project_manager_not_stated"], invented))
