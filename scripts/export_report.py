"""Write the latest feasibility report (or a given one) to docs/report/ as PDF and Word.

    python scripts/export_report.py                 # the most recently updated report
    python scripts/export_report.py --list          # list reports
    python scripts/export_report.py --id <report id> [--version 2]

Uses the same exports as the Download PDF / Download Word buttons, reading the database named in
DATABASE_URL (.env). Nothing is regenerated: the report and its numbers are exported as stored.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import report_export, reports  # noqa: E402
from app.db import close_pool, connection  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--id", help="Report id (default: the most recently updated feasibility report)")
    parser.add_argument("--version", type=int, help="Export this version instead of the latest")
    parser.add_argument("--list", action="store_true", help="List reports and exit")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "report")
    args = parser.parse_args()

    with connection() as conn:
        rows = conn.execute(
            "SELECT id, workspace_id, title, version, updated_at, content->>'format' AS format "
            "FROM reports ORDER BY updated_at DESC").fetchall()
    rows = [r for r in rows if r["format"] == str(reports.FORMAT)]
    if args.list or not rows:
        for r in rows:
            print(f"{r['id']}  v{r['version']}  {r['updated_at']:%Y-%m-%d %H:%M}  {r['title']}")
        if not rows:
            print("No feasibility reports yet: generate one in the app first.")
        return 0 if rows else 1

    row = next((r for r in rows if str(r["id"]) == args.id), None) if args.id else rows[0]
    if row is None:
        print(f"Report {args.id} not found. Use --list.")
        return 1
    ws = str(row["workspace_id"])
    report = (reports.get_version(str(row["id"]), args.version, ws) if args.version
              else reports.get_report(str(row["id"]), ws))
    if report is None:
        print(f"Version {args.version} not found.")
        return 1

    args.out.mkdir(parents=True, exist_ok=True)
    for ext, render in (("pdf", report_export.to_pdf), ("docx", report_export.to_docx)):
        path = args.out / f"Feasibility_Assessment.{ext}"
        path.write_bytes(render(report))
        print(f"Wrote {path} ({path.stat().st_size // 1024} KB)")
    print(f"Report: {report['title']} · version {report['version']}")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        close_pool()
    sys.exit(code)
