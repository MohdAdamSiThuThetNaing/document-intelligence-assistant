"""Evaluation harness: run the assessment questions against the running app and score them.

Usage:
    python scripts/evaluate.py                       # app at http://localhost:8000
    python scripts/evaluate.py --upload ./my_docs    # upload documents first (duplicates skipped)
    python scripts/evaluate.py --base-url http://localhost:8000 --cases eval/assessment_cases.json

Each case checks:
  status      the answer status is one of the expected ones (answered / partially / not_found)
  content     the answer contains the expected values (e.g. "120,000")
  sources     the answer cites the expected documents
  grounding   at least one citation quote was verified in its source
  conflict    a conflict between document versions was reported
  refusal     unanswerable questions are reported as not found / information gaps

Results are printed as a scorecard and saved to eval/last_run.json and eval/last_run.md.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _text_of(answer: dict) -> str:
    """All user-visible text of an answer, used for content checks."""
    parts = [answer.get("answer", "")]
    for conflict in answer.get("conflicts", []):
        parts.append(conflict.get("topic", ""))
        parts.append(conflict.get("resolution", ""))
        parts.extend(v.get("value", "") for v in conflict.get("values", []))
    parts.extend(answer.get("information_gaps", []))
    return " ".join(parts).lower()


def check_case(case: dict, answer: dict) -> list[tuple[str, bool, str]]:
    """Return (check name, passed, detail) for one case."""
    checks: list[tuple[str, bool, str]] = []
    status = answer.get("status")
    checks.append(("status", status in case["expect_status"], f"got '{status}', expected {case['expect_status']}"))

    text = _text_of(answer)
    for item in case.get("must_contain", []):
        options = item["any_of"]
        found = any(o.lower() in text for o in options)
        checks.append(("content", found, f"one of {options}"))

    cited_titles = [c.get("document_title") or "" for c in answer.get("citations", [])]
    for title in case.get("must_cite", []):
        ok = any(title.lower() in t.lower() for t in cited_titles)
        checks.append(("sources", ok, f"cites '{title}'"))

    if case.get("require_verified_citation"):
        verified = [c for c in answer.get("citations", []) if c.get("verified")]
        checks.append(("grounding", bool(verified), f"{len(verified)} verified citation(s)"))

    if case.get("expect_conflict"):
        conflicts = answer.get("conflicts", [])
        checks.append(("conflict", bool(conflicts), f"{len(conflicts)} conflict(s) reported"))

    if case.get("expect_gap_or_not_found"):
        ok = status == "not_found" or bool(answer.get("information_gaps"))
        checks.append(("refusal", ok, "reported as not available"))
    return checks


def _request(url: str, data: bytes | None = None, headers: dict | None = None, timeout: int = 180) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read() or b"null")


def ask(base_url: str, question: str) -> dict:
    body = json.dumps({"question": question}).encode()
    return _request(f"{base_url}/api/ask", body, {"Content-Type": "application/json"})


def upload(base_url: str, path: Path) -> str:
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    try:
        _request(f"{base_url}/api/documents", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        return "uploaded"
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            return "already uploaded"
        raise


def run(base_url: str, cases_path: Path, delay: float) -> dict:
    cases = json.loads(cases_path.read_text())["cases"]
    results = []
    for i, case in enumerate(cases):
        if i and delay:
            time.sleep(delay)  # stay under free-tier rate limits
        started = time.monotonic()
        try:
            answer = ask(base_url, case["question"])
            checks = check_case(case, answer)
            error = None
        except Exception as exc:  # noqa: BLE001 - record and continue
            answer, checks, error = {}, [("request", False, str(exc))], str(exc)
        passed = all(ok for _, ok, _ in checks)
        results.append({
            "id": case["id"],
            "question": case["question"],
            "passed": passed,
            "seconds": round(time.monotonic() - started, 1),
            "status": answer.get("status"),
            "answer": answer.get("answer"),
            "checks": [{"check": n, "passed": ok, "detail": d} for n, ok, d in checks],
            "error": error,
        })
        mark = "PASS" if passed else "FAIL"
        print(f"[{mark}] {case['id']:<28} {results[-1]['seconds']:>5}s  status={answer.get('status')}")
        for name, ok, detail in checks:
            if not ok:
                print(f"        x {name}: {detail}")

    total = len(results)
    passed = sum(r["passed"] for r in results)
    check_total = sum(len(r["checks"]) for r in results)
    check_passed = sum(c["passed"] for r in results for c in r["checks"])
    return {
        "run_at": datetime.now().isoformat(timespec="seconds"),
        "base_url": base_url,
        "cases_passed": passed,
        "cases_total": total,
        "checks_passed": check_passed,
        "checks_total": check_total,
        "results": results,
    }


def to_markdown(summary: dict) -> str:
    lines = [
        "# Evaluation results",
        "",
        f"Run at {summary['run_at']}: **{summary['cases_passed']}/{summary['cases_total']} cases passed**, "
        f"{summary['checks_passed']}/{summary['checks_total']} individual checks passed.",
        "",
        "| Case | Result | Status | Failed checks |",
        "|---|---|---|---|",
    ]
    for r in summary["results"]:
        failed = "; ".join(f"{c['check']}: {c['detail']}" for c in r["checks"] if not c["passed"]) or "-"
        lines.append(f"| {r['id']} | {'Pass' if r['passed'] else 'Fail'} | {r['status']} | {failed} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--cases", type=Path, default=ROOT / "eval" / "assessment_cases.json")
    parser.add_argument("--upload", type=Path, help="Folder of documents to upload before evaluating")
    parser.add_argument("--delay", type=float, default=2.0, help="Seconds between questions (rate limits)")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")

    if args.upload:
        for path in sorted(args.upload.iterdir()):
            if path.suffix.lower() in {".pdf", ".docx"}:
                print(f"{path.name}: {upload(base_url, path)}")

    summary = run(base_url, args.cases, args.delay)
    out = ROOT / "eval"
    (out / "last_run.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    (out / "last_run.md").write_text(to_markdown(summary))
    print(
        f"\nScore: {summary['cases_passed']}/{summary['cases_total']} cases, "
        f"{summary['checks_passed']}/{summary['checks_total']} checks. Saved eval/last_run.md"
    )
    return 0 if summary["cases_passed"] == summary["cases_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
