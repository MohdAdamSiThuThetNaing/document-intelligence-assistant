"""Extraction for spreadsheets (XLSX) and delimited data (CSV).

Both are turned into text blocks that keep each value next to its row label, column header and
exact location (`Forecast!C10:G10`, `row 4`), so answers can cite a sheet and cell range.
The parsed cells are also kept as structured data for deterministic calculations.

XLSX
- Every sheet is read twice: once for formulas, once for the values Excel last calculated.
  A formula cell is shown with its value and its formula; a formula whose value was never
  calculated is reported as missing, never guessed.
- A row whose cells after the label are text or years becomes the column header for the rows
  below it, until a blank row. A row with a single short text cell labels the group of rows
  that follow (e.g. "Capital allowance (AUD)" above "Stadium").

CSV
- The delimiter and text encoding are detected. Each row becomes a block with column names.
- Blank cells are recorded as missing values (not zero). A column with the same value in every
  row is stated once instead of on every row.

Nothing here depends on a particular file: it works from the sheet layout only.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries

from app.ingestion.extract import Block, ExtractedDocument, ExtractionError

MAX_CSV_ROWS = 5000
HEADING_MAX_CHARS = 60


# --------------------------------------------------------------------------- formatting


def to_number(value):
    """Parse '1,200', '$84', '12.5%' etc. Returns int/float, or the original value."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    clean = re.sub(r"^[A-Z]{0,3}\$|[,\s]", "", text)
    percent = clean.endswith("%")
    clean = clean.rstrip("%")
    if re.fullmatch(r"-?\d+", clean):
        number = int(clean)
    elif re.fullmatch(r"-?\d*\.\d+", clean):
        number = float(clean)
    else:
        return value
    return number / 100 if percent else number


def format_value(value, number_format: str | None = None) -> str:
    if value is None:
        return "(blank)"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:10]
    if isinstance(value, (int, float)) and number_format and "%" in number_format:
        return f"{value * 100:g}%"
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        number = int(value)
        return str(number) if 1900 <= number <= 2100 else f"{number:,}"
    if isinstance(value, float):
        return f"{value:,.6g}" if abs(value) >= 1000 else f"{value:g}"
    return " ".join(str(value).split())


def _is_header_value(value) -> bool:
    if isinstance(value, str):
        return True
    return isinstance(value, int) and 1900 <= value <= 2100  # year columns


def _json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


# --------------------------------------------------------------------------- reference helpers


def merge_refs(refs: list[str]) -> str | None:
    """Combine cell references into one range per sheet: ['S!B8:G8', 'S!B9:G9'] -> 'S!B8:G9'.
    CSV row references ('row 4') combine into 'rows 2-6'."""
    refs = [r for r in refs if r]
    if not refs:
        return None
    spans = [m for r in refs if (m := re.fullmatch(r"rows? (\d+)(?:-(\d+))?", r))]
    if spans and len(spans) == len(refs):
        low = min(int(m.group(1)) for m in spans)
        high = max(int(m.group(2) or m.group(1)) for m in spans)
        return f"row {low}" if low == high else f"rows {low}-{high}"
    sheets: dict[str, list[int]] = {}
    for ref in refs:
        if "!" not in ref:
            continue
        sheet, cells = ref.rsplit("!", 1)
        min_col, min_row, max_col, max_row = range_boundaries(cells)
        box = sheets.setdefault(sheet, [min_col, min_row, max_col, max_row])
        box[0], box[1] = min(box[0], min_col), min(box[1], min_row)
        box[2], box[3] = max(box[2], max_col), max(box[3], max_row)
    parts = []
    for sheet, (c1, r1, c2, r2) in sheets.items():
        start, end = f"{get_column_letter(c1)}{r1}", f"{get_column_letter(c2)}{r2}"
        parts.append(f"{sheet}!{start}" if start == end else f"{sheet}!{start}:{end}")
    return "; ".join(parts) or None


# --------------------------------------------------------------------------- XLSX


def extract_xlsx(data: bytes) -> ExtractedDocument:
    try:
        formulas = load_workbook(io.BytesIO(data), data_only=False)
        values = load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:  # noqa: BLE001 - any parse error means an unreadable file
        raise ExtractionError("This file is not a readable Excel workbook.") from exc

    blocks: list[Block] = []
    structured_sheets = []
    notes: list[str] = []
    formula_count = 0
    uncalculated: list[str] = []

    for ws in formulas.worksheets:
        wv = values[ws.title]
        cells: dict[str, dict] = {}
        rows: list[list[tuple[str, object, object, str]]] = []  # (coord, cached value, formula, format)
        for row in ws.iter_rows():
            items = []
            for cell in row:
                if cell.value is None:
                    continue
                formula = cell.value if isinstance(cell.value, str) and cell.value.startswith("=") else None
                cached = wv[cell.coordinate].value if formula else cell.value
                items.append((cell.coordinate, cached, formula, cell.number_format))
                cells[cell.coordinate] = {"v": _json_value(cached), "f": formula, "fmt": cell.number_format}
                if formula:
                    formula_count += 1
                    if cached is None:
                        uncalculated.append(f"{ws.title}!{cell.coordinate}")
            rows.append(items)
        structured_sheets.append({"name": ws.title, "dimensions": ws.dimensions, "cells": cells})
        blocks.extend(_sheet_blocks(ws.title, rows))

    if formula_count:
        notes.append(
            f"The workbook has {formula_count} formula cells. Their values are the results Excel last "
            "calculated for the inputs saved in the file; results for other input values (for example "
            "other scenarios) are not stored in the file."
        )
    if uncalculated:
        listed = ", ".join(uncalculated[:20]) + (" …" if len(uncalculated) > 20 else "")
        notes.append(f"{len(uncalculated)} formula cells have no calculated value in the file: {listed}.")

    blocks.extend(Block(text=n, section="Data quality notes", kind="paragraph") for n in notes)
    summary = f"{len(structured_sheets)} sheet{'s' if len(structured_sheets) != 1 else ''}, {formula_count} formulas"
    return ExtractedDocument(
        "xlsx", blocks, page_count=None,
        structured={"type": "xlsx", "sheets": structured_sheets}, data_summary=summary, quality_notes=notes,
    )


def _sheet_blocks(sheet: str, rows: list[list[tuple]]) -> list[Block]:
    blocks: list[Block] = []
    header: dict[str, str] | None = None
    group: str | None = None
    title: str | None = None
    data_started = False

    def ref_of(items) -> str:
        first, last = items[0][0], items[-1][0]
        return f"{sheet}!{first}" if first == last else f"{sheet}!{first}:{last}"

    for items in rows:
        if not items:
            header = None  # a blank row ends the current table
            continue
        texts = [i for i in items if isinstance(i[1], str) and not i[2]]

        # A single text cell: sheet title, group label or a note.
        if len(items) == 1 and texts:
            text = " ".join(str(items[0][1]).split())
            if title is None:
                title = text
                blocks.append(Block(text=f"Sheet {sheet}: {text}", section=sheet, kind="heading"))
            elif not data_started:  # subtitle under the sheet title
                blocks.append(Block(text=f"{text} [{ref_of(items)}]", section=sheet, kind="paragraph", ref=ref_of(items)))
            elif len(text) <= HEADING_MAX_CHARS and not text.endswith("."):
                group = text
                header = None
                blocks.append(Block(text=f"{text} [{ref_of(items)}]", section=sheet, kind="paragraph", ref=ref_of(items)))
            else:
                blocks.append(Block(text=f"Note [{ref_of(items)}]: {text}", section=sheet, kind="paragraph", ref=ref_of(items)))
            continue

        if title is None:
            title = sheet
            blocks.append(Block(text=f"Sheet {sheet}", section=sheet, kind="heading"))

        data_started = True
        label_cell, rest = items[0], items[1:]
        label = " ".join(str(label_cell[1]).split()) if label_cell[1] is not None else label_cell[0]

        # Column header row: a text label followed by text or year cells.
        if len(rest) >= 2 and isinstance(label_cell[1], str) and all(_is_header_value(i[1]) and not i[2] for i in rest):
            header = {_column(i[0]): format_value(i[1]) for i in rest}
            group = label if label.lower() not in {"metric", "item", "description", "name"} else group
            columns = ", ".join(header.values())
            blocks.append(Block(text=f"Table columns [{ref_of(items)}]: {label} | {columns}",
                                section=sheet, kind="table", ref=ref_of(items)))
            continue

        name = f"{group} › {label}" if group else label
        parts = []
        for coord, cached, formula, fmt in rest:
            column = header.get(_column(coord)) if header else None
            shown = format_value(cached, fmt) if not (formula and cached is None) else "(not calculated in the file)"
            parts.append(f"{column} = {shown}" if column else shown)
        formula_cells = [(coord, formula) for coord, _, formula, _ in rest if formula]
        text = f"{name} [{ref_of(items)}]: " + "; ".join(parts)
        if formula_cells:
            coord, formula = formula_cells[0]
            text += f" (calculated; formula in {coord}: {formula}"
            text += ", same pattern across the row)" if len(formula_cells) > 1 else ")"
        blocks.append(Block(text=text, section=sheet, kind="table", ref=ref_of(items)))
    return blocks


def _column(coord: str) -> str:
    return re.match(r"[A-Z]+", coord).group(0)


# --------------------------------------------------------------------------- CSV


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ExtractionError("The CSV file's text encoding could not be read.")


def extract_csv(data: bytes) -> ExtractedDocument:
    text = _decode(data)
    sample = text[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    table = [row for row in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in row)]
    if len(table) < 2:
        raise ExtractionError("The CSV file needs a header row and at least one data row.")

    header = [h.strip() or f"column_{i + 1}" for i, h in enumerate(table[0])]
    body = table[1:]
    notes: list[str] = []
    if len(body) > MAX_CSV_ROWS:
        notes.append(f"Only the first {MAX_CSV_ROWS:,} of {len(body):,} rows were indexed.")
        body = body[:MAX_CSV_ROWS]
    width = len(header)
    rows = [[(r[i].strip() if i < len(r) else "") for i in range(width)] for r in body]
    ragged = [n + 2 for n, r in enumerate(body) if len(r) != width]
    if ragged:
        notes.append(f"{len(ragged)} rows have a different number of cells than the header (rows {', '.join(map(str, ragged[:10]))}).")

    parsed = [[to_number(v) if v != "" else None for v in r] for r in rows]
    constant = {i for i in range(width) if len({r[i] for r in rows}) == 1 and rows[0][i] != ""} if len(rows) > 1 else set()
    missing = [{"row": n + 2, "column": header[i]} for n, r in enumerate(rows) for i in range(width) if r[i] == ""]
    key = 0  # first column labels the row (e.g. year, id, name)

    blocks = [
        Block(text=f"Data table: {len(rows)} rows", section="Data table", kind="heading"),
        Block(text=f"Table columns [row 1]: {' | '.join(header)}", section="Data table", kind="table", ref="row 1"),
    ]
    for i in sorted(constant):
        blocks.append(Block(text=f"Column {header[i]} has the same value in every row: {rows[0][i]}",
                            section="Data table", kind="paragraph", ref=merge_refs([f"row {2}", f"row {len(rows) + 1}"])))
    for n, (raw, values) in enumerate(zip(rows, parsed, strict=True)):
        line_no = n + 2
        cells = [f"{header[i]} = {format_value(values[i]) if raw[i] != '' else '(blank: value missing)'}"
                 for i in range(width) if i != key and i not in constant]
        blocks.append(Block(text=f"Row {line_no} ({header[key]} {raw[key] or '(blank)'}): " + "; ".join(cells),
                            section="Data table", kind="table", ref=f"row {line_no}"))

    for i in range(width):
        numbers = [(v, rows[n][key]) for n, r in enumerate(parsed) if isinstance((v := r[i]), (int, float))]
        if i == key or i in constant or len(numbers) < 2 or len(numbers) < (len(rows) - sum(1 for r in rows if r[i] == "")):
            continue
        low, high = min(numbers), max(numbers)
        blank = sum(1 for r in rows if r[i] == "")
        text = (f"Column {header[i]}: {len(numbers)} numeric values, lowest {format_value(low[0])} "
                f"({header[key]} {low[1]}), highest {format_value(high[0])} ({header[key]} {high[1]})")
        text += f", {blank} blank" if blank else ""
        blocks.append(Block(text=text, section="Column summary", kind="paragraph", ref=merge_refs(["row 2", f"row {len(rows) + 1}"])))

    for m in missing:
        label = rows[m["row"] - 2][key]
        note = (f"{m['column']} is blank in row {m['row']} ({header[key]} {label}). "
                "A blank cell means the value is not available; it is not zero.")
        notes.append(note)
        blocks.append(Block(text=note, section="Data quality notes", kind="paragraph", ref=f"row {m['row']}"))
    blocks.extend(Block(text=n, section="Data quality notes", kind="paragraph") for n in notes if n not in
                  {b.text for b in blocks})

    summary = f"{len(rows)} rows × {width} columns" + (f", {len(missing)} blank cell{'s' if len(missing) != 1 else ''}" if missing else "")
    structured = {
        "type": "csv", "delimiter": dialect.delimiter, "columns": header,
        "rows": [[_json_value(v) for v in r] for r in parsed], "missing": missing,
    }
    return ExtractedDocument("csv", blocks, structured=structured, data_summary=summary, quality_notes=notes)
