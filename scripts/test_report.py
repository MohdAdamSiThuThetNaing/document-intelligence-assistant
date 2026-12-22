"""Run the automated tests and write docs/TEST_RESULTS.md, grouped by the assignment's testing areas.

    TEST_DATABASE_URL=postgresql://$USER@localhost:5432/docintel_test python scripts/test_report.py

The tests use a real PostgreSQL + pgvector database and an offline fake language model, so they
need no API key and cost nothing. The report lists every test under the area it covers (a test
can cover more than one) and the pass/fail result of this run.
"""

from __future__ import annotations

import platform
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The testing areas named in the assignment, then the other areas the suite covers. A test belongs
# to an area by its file (first match) and, in addition, by words in its name.
AREAS = [
    ("OCR and document ingestion", ("test_processing", "test_ocr_layout", "test_tabular"), r"ocr|scan|upload|extract|ingest|docx|pdf|csv|xlsx"),
    ("Retrieval and citation accuracy", ("test_rag",), r"cit|quote|retriev|rerank|filter|rewrite|follow|cell_range|grounded|verif"),
    ("Conflicting document resolution", ("test_analysis",), r"conflict|supersed|version|authority|rank|precedence|relationship"),
    ("Financial calculations", ("test_finance",), r"finance|formula|scenario|cagr|growth|calculation|workbook|totals|additive"),
    ("Missing information", (), r"missing|gap|not_found|no_evidence|unanswer|hallucinat|unsupported|blank|not_stated|invented"),
    ("Workspace isolation and security", ("test_security",), r"isolation|permission|role|viewer|other_workspace|unauthor|auth|login|password|injection|upload_valid|reject"),
    ("Error handling and recovery", ("test_jobs", "test_llm", "test_requirements", "test_lifecycle"), r"error|retry|fail|cancel|recover|stale|crash|overload|fallback|404|refus"),
    ("Report generation and editing", ("test_reports",), r"report|section|edit|version|restore|export"),
    ("External research and agents", ("test_research",), r"research|abs|external|route|routing|model_for|fetch|redirect"),
    ("Suggested questions and evaluation", ("test_suggestions", "test_evaluate", "test_api"), r"suggest|evaluat|feasibility_cases"),
]


def run_tests(junit: Path) -> int:
    cmd = [sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}", "-p", "no:cacheprovider"]
    return subprocess.run(cmd, cwd=ROOT).returncode


def parse(junit: Path) -> tuple[list[dict], float]:
    root = ET.parse(junit).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    tests = []
    for case in suite.iter("testcase"):
        outcome = "passed"
        for tag in ("failure", "error"):
            if case.find(tag) is not None:
                outcome = "failed"
        if case.find("skipped") is not None:
            outcome = "skipped"
        module = case.get("classname", "").split(".")[-1]
        tests.append({"module": module, "name": case.get("name", ""), "seconds": float(case.get("time", 0)),
                      "outcome": outcome})
    return tests, float(suite.get("time", 0))


def areas_of(test: dict) -> list[str]:
    found = []
    for area, modules, words in AREAS:
        if test["module"] in modules or re.search(words, test["name"], re.I):
            found.append(area)
    return found or ["Other"]


def describe(name: str) -> str:
    base = re.sub(r"\[.*\]$", "", name).removeprefix("test_").replace("_", " ")
    param = re.search(r"\[(.*)\]$", name)
    return base + (f" ({param.group(1)})" if param else "")


def report(tests: list[dict], seconds: float, code: int) -> str:
    by_area: dict[str, list[dict]] = defaultdict(list)
    for t in tests:
        for area in areas_of(t):
            by_area[area].append(t)
    passed = sum(t["outcome"] == "passed" for t in tests)
    failed = sum(t["outcome"] == "failed" for t in tests)
    skipped = sum(t["outcome"] == "skipped" for t in tests)
    lines = [
        "# Automated test results",
        "",
        f"Run on {datetime.now().strftime('%d %B %Y %H:%M')} · Python {platform.python_version()} · {platform.system()} "
        f"{platform.machine()} · {seconds:.0f} s",
        "",
        f"**{passed} passed, {failed} failed, {skipped} skipped** of {len(tests)} tests"
        + (" — all tests pass." if code == 0 and not failed else "."),
        "",
        "The tests run against a real PostgreSQL + pgvector database with an **offline fake language model** "
        "(no API key, no cost), so the results do not depend on Gemini. The fake model returns fixed "
        "responses, including deliberately invented quotes and charts, to prove that the verification "
        "code removes them. Answer quality with the real model is measured separately by the evaluation "
        "harness (`scripts/evaluate.py`, README Section 8.1b).",
        "",
        "## By testing area",
        "",
        "| Area | Tests | Passed | Failed |",
        "|---|---|---|---|",
    ]
    order = [a for a, _, _ in AREAS] + ["Other"]
    for area in order:
        items = by_area.get(area, [])
        if items:
            lines.append(f"| {area} | {len(items)} | {sum(t['outcome'] == 'passed' for t in items)} | "
                         f"{sum(t['outcome'] == 'failed' for t in items)} |")
    lines += ["", "A test appears under every area it covers, so the area counts add up to more than the total.", ""]
    for area in order:
        items = by_area.get(area, [])
        if not items:
            continue
        lines += [f"### {area}", ""]
        for t in sorted(items, key=lambda t: (t["module"], t["name"])):
            mark = {"passed": "✅", "failed": "❌", "skipped": "⏭️"}[t["outcome"]]
            lines.append(f"- {mark} `{t['module']}` · {describe(t['name'])}")
        lines.append("")
    if failed:
        lines += ["## Failed tests", ""] + [f"- `{t['module']}::{t['name']}`" for t in tests if t["outcome"] == "failed"]
    return "\n".join(lines) + "\n"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        junit = Path(tmp) / "junit.xml"
        code = run_tests(junit)
        if not junit.exists():
            print("pytest did not produce results; is TEST_DATABASE_URL set?")
            return code or 1
        tests, seconds = parse(junit)
    out = ROOT / "docs" / "TEST_RESULTS.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(report(tests, seconds, code))
    print(f"Wrote {out.relative_to(ROOT)}")
    return code


if __name__ == "__main__":
    sys.exit(main())
