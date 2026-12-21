"""Turn finance-engine results into numbered sources (C1, C2 ...) for answers and reports.

The language model never calculates: it is given the engine's results as text, cites them like
document passages, and its quotes are verified against that text.
"""

from __future__ import annotations

import re

from app.finance.engine import finance_for_workspace
from app.ingestion.tabular import format_value
from app.rag.retrieve import Source

FINANCE_WORDS = re.compile(
    r"scenario|downside|upside|base case|sensitiv|growth|cagr|projection|forecast|surplus|revenue|"
    r"cost|income|visits|spend|return|calculat|what if|increase|decrease|trend|compare", re.I)


def _pct(x: float | None) -> str:
    return "not available" if x is None else f"{x * 100:.2f}%"


def _workbook_texts(r: dict) -> list[tuple[str, str]]:
    check = r["check"]
    status = (f"all {check['checked']} formulas reproduce the values saved by Excel" if check["ok"]
              else f"{check['matched']} of {check['checked']} formulas reproduce Excel's saved values; "
                   "results may differ from the workbook")
    switch = r["scenario_switch"]
    out = []
    for run in r["runs"]:
        if switch:
            title = (f"{run['scenario']} scenario ({switch['cell']} '{switch['label']}' = {run['input']}"
                     f"{', the case saved in the file' if run['is_saved_case'] else ''})")
        else:
            title = "Recalculated workbook (no scenario switch found)"
        lines = [f"Finance engine, {r['filename']}: {title}. Check: {status}."]
        for row in run["rows"]:
            values = row["values"]
            shown = "; ".join(
                f"{h} = {format_value(v)}" if h else format_value(v) for h, v in zip(row["headers"], values))
            line = f"{row['label']} [{row['ref']}]: {shown}"
            numbers = [v for v in values if isinstance(v, (int, float))]
            if len(numbers) > 1 and all(row["headers"]):
                line += f" (sum of the {len(numbers)} columns = {format_value(sum(numbers))})"
            lines.append(line)
        if run["blank_inputs"]:
            lines.append(f"Blank input cells read as 0: {', '.join(run['blank_inputs'])}.")
        if run["problems"]:
            lines.append(f"Cells that could not be recalculated: {'; '.join(run['problems'])}.")
        out.append((title, "\n".join(lines)))
    return out


def _table_text(r: dict) -> tuple[str, str]:
    lines = [f"Finance engine, {r['filename']}: growth calculated from the data table (key column {r['key']})."]
    for s in r["series"]:
        steps = "; ".join(
            f"{g['from']}→{g['to']} {_pct(g['growth']) if g['growth'] is not None else g.get('note', 'not available')}"
            for g in s["growth"])
        lines.append(
            f"{s['column']}: CAGR {s['first']['key']}–{s['last']['key']} = {_pct(s['cagr'])} "
            f"(from {format_value(s['first']['value'])} to {format_value(s['last']['value'])}; {s['basis']}). "
            f"Year-on-year: {steps}.")
    return "Growth from the data table", "\n".join(lines)


def finance_sources(workspace_id: str, question: str, retrieved: list[Source], start: int = 1,
                    force: bool = False) -> list[Source]:
    """Calculation sources for the financial documents the question touches (all of them when
    the router decided the question needs calculations)."""
    retrieved_docs = {s.document_id for s in retrieved}
    results = finance_for_workspace(workspace_id)
    wanted = [r for r in results if force or r["document_id"] in retrieved_docs or FINANCE_WORDS.search(question)]
    sources: list[Source] = []
    for r in wanted:
        if r.get("error"):
            continue
        texts = _workbook_texts(r) if r["type"] == "xlsx" else [_table_text(r)]
        doc = next((s for s in retrieved if s.document_id == r["document_id"]), None)
        for title, text in texts:
            sources.append(Source(
                source_id=f"C{start + len(sources)}", kind="calc", document_id=r["document_id"],
                document_title=r["title"], filename=r["filename"],
                doc_role=doc.doc_role if doc else None, status=doc.status if doc else None,
                document_date=doc.document_date if doc else None, page_start=None, page_end=None,
                section=f"Finance engine: {title}", text=text,
            ))
    return sources
