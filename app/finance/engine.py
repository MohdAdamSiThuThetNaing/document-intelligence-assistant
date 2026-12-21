"""Deterministic financial calculations on uploaded spreadsheets and data tables.

Numbers in answers and reports come from here, not from the language model:

Workbooks (XLSX)
1. Check: every formula is recalculated and compared with the value Excel saved. A model is
   only used for scenarios if the engine reproduces Excel's results.
2. Scenarios: a scenario switch is found from the formulas themselves: an input cell that
   CHOOSE(...) uses to pick between options (e.g. =CHOOSE(C5, C9, C10, C11)). The options are
   named from the row labels of the cells they pick (Downside / Base / Upside). No sheet name,
   cell or label is assumed.
3. Each scenario is recalculated by setting the switch and re-running every formula. Output
   rows (rows that contain formulas) are returned per scenario with their cell ranges.

Data tables (CSV)
- Per numeric column: year-on-year growth between consecutive available values and the
  compound annual growth rate (CAGR) from the first to the last available value. Missing
  values are never filled in: growth across a gap is reported as not available, and the CAGR
  says which values it used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from openpyxl.utils import column_index_from_string, get_column_letter

from app.db import connection
from app.finance.formula import FormulaError, Workbook, parse, references

TOLERANCE = 1e-6


def _col(coord: str) -> str:
    return re.match(r"[A-Z]+", coord).group(0)


def _row(coord: str) -> int:
    return int(re.search(r"\d+", coord).group(0))


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _close(a, b) -> bool:
    if _is_number(a) and _is_number(b):
        return abs(a - b) <= TOLERANCE * max(1.0, abs(a), abs(b))
    return a == b


# --------------------------------------------------------------------------- workbook layout


@dataclass
class OutputRow:
    sheet: str
    label: str
    cells: list[str]  # value cells in column order
    headers: list[str | None]  # column header per value cell (e.g. year), None if no header

    @property
    def ref(self) -> str:
        return f"{self.sheet}!{self.cells[0]}" if len(self.cells) == 1 else f"{self.sheet}!{self.cells[0]}:{self.cells[-1]}"


def _rows(cells: dict) -> dict[int, list[str]]:
    rows: dict[int, list[str]] = {}
    for coord in cells:
        rows.setdefault(_row(coord), []).append(coord)
    for coords in rows.values():
        coords.sort(key=lambda c: column_index_from_string(_col(c)))
    return dict(sorted(rows.items()))


def _label_left_of(cells: dict, coord: str) -> str | None:
    """The nearest text cell to the left in the same row (the row's label)."""
    row, col = _row(coord), column_index_from_string(_col(coord))
    for c in range(col - 1, 0, -1):
        cell = cells.get(f"{get_column_letter(c)}{row}")
        if cell and isinstance(cell.get("v"), str) and not cell.get("f"):
            return " ".join(cell["v"].split())
    return None


def output_rows(wb: Workbook) -> list[OutputRow]:
    """Rows that contain formulas, with their label and column headers (same rules as extraction)."""
    out = []
    for sheet, cells in wb.sheets.items():
        header: dict[str, str] | None = None
        previous_row = None
        for row, coords in _rows(cells).items():
            if previous_row is not None and row != previous_row + 1:
                header = None  # a blank row ends a table
            previous_row = row
            values = [cells[c] for c in coords]
            first = values[0]
            label = " ".join(first["v"].split()) if isinstance(first.get("v"), str) and not first.get("f") else None
            rest = list(zip(coords[1:], values[1:]))
            if label and len(rest) >= 2 and all(
                not v.get("f") and (isinstance(v.get("v"), str) or (_is_number(v.get("v")) and 1900 <= v["v"] <= 2100))
                for _, v in rest
            ):
                header = {_col(c): str(v["v"]) for c, v in rest}
                continue
            if label and any(v.get("f") for _, v in rest):
                value_cells = [c for c, _ in rest]
                out.append(OutputRow(sheet, label, value_cells,
                                     [header.get(_col(c)) if header else None for c in value_cells]))
    return out


# --------------------------------------------------------------------------- checks and scenarios


def verify(wb: Workbook) -> dict:
    """Recalculate every formula and compare with Excel's saved results."""
    checked, matched, mismatches, errors, uncalculated = 0, 0, [], [], 0
    for sheet, cells in wb.sheets.items():
        for coord, cell in cells.items():
            if not cell.get("f"):
                continue
            try:
                value = wb.value(sheet, coord)
            except FormulaError as exc:
                errors.append({"cell": f"{sheet}!{coord}", "error": str(exc)})
                continue
            if cell.get("v") is None:
                uncalculated += 1  # nothing saved to compare with
                continue
            checked += 1
            if _close(value, cell["v"]):
                matched += 1
            else:
                mismatches.append({"cell": f"{sheet}!{coord}", "excel": cell["v"], "engine": value})
    return {"checked": checked, "matched": matched, "mismatches": mismatches[:20], "errors": errors[:20],
            "uncalculated_in_file": uncalculated, "ok": checked > 0 and matched == checked and not errors}


def _resolve_input(wb: Workbook, sheet: str, node) -> tuple[str, str] | None:
    """Follow a reference through plain '=OtherCell' links to the input cell it comes from."""
    if node[0] != "ref":
        return None
    refs = references("=" + node[1], sheet)
    if len(refs) != 1:
        return None
    seen = set()
    target = refs[0]
    while target not in seen:
        seen.add(target)
        cell = wb.cell(*target)
        if cell is None or not cell.get("f"):
            return target if cell is not None and _is_number(cell.get("v")) else None
        inner = parse(cell["f"])
        if inner[0] != "ref":
            return None
        nxt = references(cell["f"], target[0])
        if len(nxt) != 1:
            return None
        target = nxt[0]
    return None


def find_scenarios(wb: Workbook) -> list[dict]:
    """Scenario switches: input cells that CHOOSE(...) uses to pick one of several options."""
    found: dict[tuple[str, str], dict] = {}

    def walk(node, sheet, coord):
        if node[0] == "call":
            if node[1] == "CHOOSE" and len(node[2]) >= 3:
                selector = _resolve_input(wb, sheet, node[2][0])
                if selector and selector not in found:
                    options = []
                    for i, arg in enumerate(node[2][1:], start=1):
                        name = None
                        if arg[0] == "ref":
                            ref_sheet, ref_cell = references("=" + arg[1], sheet)[0]
                            name = _label_left_of(wb.sheets[ref_sheet], ref_cell)
                        options.append({"value": i, "name": name or f"Option {i}"})
                    sel_sheet, sel_cell = selector
                    found[selector] = {
                        "cell": f"{sel_sheet}!{sel_cell}", "sheet": sel_sheet, "coord": sel_cell,
                        "label": _label_left_of(wb.sheets[sel_sheet], sel_cell) or f"{sel_sheet}!{sel_cell}",
                        "current": wb.cell(sel_sheet, sel_cell)["v"], "options": options,
                        "used_by": f"{sheet}!{coord}",
                    }
            for arg in node[2]:
                walk(arg, sheet, coord)
        elif node[0] == "bin":
            walk(node[2], sheet, coord)
            walk(node[3], sheet, coord)
        elif node[0] == "neg":
            walk(node[1], sheet, coord)

    for sheet, cells in wb.sheets.items():
        for coord, cell in cells.items():
            if cell.get("f"):
                try:
                    walk(parse(cell["f"]), sheet, coord)
                except FormulaError:
                    continue
    return list(found.values())


def _row_values(wb: Workbook, row: OutputRow) -> tuple[list, list[str]]:
    values, problems = [], []
    for coord in row.cells:
        try:
            values.append(wb.value(row.sheet, coord))
        except FormulaError as exc:
            values.append(None)
            problems.append(f"{row.sheet}!{coord}: {exc}")
    return values, problems


def analyse_workbook(structured: dict) -> dict:
    wb = Workbook.from_structured(structured)
    check = verify(wb)
    rows = output_rows(wb)
    scenarios = find_scenarios(wb)
    switch = scenarios[0] if scenarios else None
    runs = []
    variants = switch["options"] if switch else [{"value": None, "name": "As saved in the file"}]
    for option in variants:
        overrides = {(switch["sheet"], switch["coord"]): option["value"]} if switch else {}
        run_wb = wb.with_inputs(overrides)
        out_rows, problems = [], []
        for row in rows:
            values, errs = _row_values(run_wb, row)
            problems.extend(errs)
            out_rows.append({"label": row.label, "sheet": row.sheet, "ref": row.ref, "cells": row.cells,
                             "headers": row.headers, "values": values})
        runs.append({"scenario": option["name"], "input": option["value"],
                     "is_saved_case": switch is None or option["value"] == switch["current"],
                     "rows": out_rows, "problems": problems[:20],
                     "blank_inputs": sorted(f"{s}!{c}" for s, c in run_wb.blanks_read)[:20]})
    return {"type": "xlsx", "check": check, "scenario_switch": switch, "other_switches": scenarios[1:],
            "runs": runs}


# --------------------------------------------------------------------------- CSV series


def analyse_table(structured: dict) -> dict:
    columns, rows = structured["columns"], structured["rows"]
    key = columns[0]
    keys = [r[0] for r in rows]
    numeric_keys = all(_is_number(k) for k in keys)
    series = []
    for i, name in enumerate(columns[1:], start=1):
        values = [r[i] if i < len(r) else None for r in rows]
        present = [(k, v) for k, v in zip(keys, values) if _is_number(v)]
        if len(present) < 2 or len(present) < sum(1 for v in values if v is not None):
            continue  # not a numeric column
        missing = [k for k, v in zip(keys, values) if v is None]
        growth = []
        for (k0, v0), (k1, v1) in zip(zip(keys, values), list(zip(keys, values))[1:]):
            if _is_number(v0) and _is_number(v1) and v0 != 0:
                growth.append({"from": k0, "to": k1, "growth": v1 / v0 - 1})
            else:
                growth.append({"from": k0, "to": k1, "growth": None,
                               "note": "not available: a value is missing" if (v0 is None or v1 is None) else "not defined"})
        (k_first, v_first), (k_last, v_last) = present[0], present[-1]
        periods = (k_last - k_first) if numeric_keys else (keys.index(k_last) - keys.index(k_first))
        cagr = (v_last / v_first) ** (1 / periods) - 1 if periods and v_first > 0 and v_last > 0 else None
        series.append({
            "column": name, "values": dict(zip(map(str, keys), values)), "missing": missing,
            "first": {"key": k_first, "value": v_first}, "last": {"key": k_last, "value": v_last},
            "periods": periods, "cagr": cagr, "growth": growth,
            "basis": (f"CAGR from {key} {k_first} to {k_last} over {periods} periods"
                      + (f"; missing values ({', '.join(map(str, missing))}) are not used or filled in" if missing else "")),
        })
    return {"type": "csv", "key": key, "keys": keys, "series": series}


# --------------------------------------------------------------------------- workspace


def finance_for_workspace(workspace_id: str, document_ids: list[str] | None = None) -> list[dict]:
    with connection() as conn:
        docs = conn.execute(
            "SELECT id, title, filename, file_type, structured FROM documents "
            "WHERE workspace_id = %s AND structured IS NOT NULL AND (%s::uuid[] IS NULL OR id = ANY(%s::uuid[])) "
            "ORDER BY filename",
            (workspace_id, document_ids, document_ids),
        ).fetchall()
    results = []
    for d in docs:
        base = {"document_id": str(d["id"]), "title": d["title"], "filename": d["filename"]}
        try:
            data = analyse_workbook(d["structured"]) if d["file_type"] == "xlsx" else analyse_table(d["structured"])
        except Exception as exc:  # noqa: BLE001 - one bad file must not hide the others
            data = {"type": d["file_type"], "error": f"Could not calculate: {exc}"}
        results.append({**base, **data})
    return results
