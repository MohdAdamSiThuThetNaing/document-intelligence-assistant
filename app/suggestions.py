"""Suggested questions built from what the workspace actually contains.

No model call and no fixed list: each suggestion comes from something the documents, the workspace
analysis, the finance engine or the research run found, so new documents bring new suggestions.
"""

from __future__ import annotations

from app.db import connection

FACT_QUESTIONS = (
    ("budget", "What is the currently approved budget?"),
    ("completion_period", "What is the approved delivery period?"),
    ("completion_date", "When is the project due to be completed?"),
    ("project_manager", "Who is the project manager?"),
    ("scope", "What is included in the project scope?"),
)
LIMIT = 6


def suggestions(workspace_id: str) -> list[dict]:
    from app.analysis import get_analysis
    from app.finance.engine import finance_for_workspace
    from app.research import agent as research_agent

    out: list[dict] = []

    def add(question: str, basis: str) -> None:
        if question not in {s["question"] for s in out}:
            out.append({"question": question, "basis": basis})

    with connection() as conn:
        fields = {r["field"] for r in conn.execute(
            "SELECT DISTINCT f.field FROM facts f JOIN documents d ON d.id = f.document_id WHERE d.workspace_id = %s",
            (workspace_id,)).fetchall()}
        roles = {r["doc_role"] for r in conn.execute(
            "SELECT DISTINCT doc_role FROM documents WHERE workspace_id = %s", (workspace_id,)).fetchall()}
        superseded = conn.execute(
            "SELECT s.title AS newer, t.title AS older FROM document_relations r "
            "JOIN documents s ON s.id = r.source_id JOIN documents t ON t.id = r.target_id "
            "WHERE r.workspace_id = %s AND r.relation = 'supersedes' LIMIT 1", (workspace_id,)).fetchone()
    if not roles:
        return []

    for field, question in FACT_QUESTIONS[:2]:
        if field in fields:
            add(question, f"A document states the {field.replace('_', ' ')}.")
    if superseded:
        add(f"What changed between the {superseded['older']} and the {superseded['newer']}?",
            "One document supersedes another.")

    analysis = get_analysis(workspace_id)
    for c in analysis["conflicts"][:1]:
        add(f"Which {c['topic'].lower()} applies, and why do the documents differ?", "The documents disagree on this.")

    for r in finance_for_workspace(workspace_id):
        if r.get("error"):
            continue
        if r["type"] == "xlsx" and r.get("scenario_switch"):
            rows = [row for row in r["runs"][0]["rows"] if len([h for h in row["headers"] if h]) >= 2]
            target = next((row for row in rows if "surplus" in row["label"].lower()), None) or \
                next((row for row in rows if any(w in row["label"].lower() for w in ("profit", "net", "revenue"))), None)
            if target:
                low = r["scenario_switch"]["options"][0]["name"].lower()
                add(f"What is the {target['label'].split('(')[0].strip().lower()} under the {low} scenario for each year?",
                    f"{r['filename']} has a scenario switch.")
        elif r["type"] == "csv" and r["series"]:
            s = max(r["series"], key=lambda x: "total" in str(x["column"]).lower())
            column = str(s["column"]).replace("_", " ")
            add(f"What is the compound annual growth rate of {column} from {s['first']['key']} to {s['last']['key']}?",
                f"{r['filename']} has a {column} series.")

    if "risk_register" in roles:
        add("What are the highest-rated risks and how will they be mitigated?", "A risk register is in the register.")
    findings = ((research_agent.latest(workspace_id).get("run") or {}).get("findings") or {}).get("findings") or []
    if findings:
        add(f"What does the external research show about {findings[0]['topic'].lower()}?", "External research has been run.")
    for g in analysis["gaps"][:1]:
        add(f"What do the documents say about {g['item'].lower()}?", "The analysis lists this as missing or unconfirmed.")
    for field, question in FACT_QUESTIONS[2:]:
        if field in fields:
            add(question, f"A document states the {field.replace('_', ' ')}.")
    return out[:LIMIT]
