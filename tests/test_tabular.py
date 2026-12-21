"""Excel and CSV ingestion: values with headers and cell ranges, formulas, missing data."""

import io

import pytest
from openpyxl import Workbook

from app.ingestion.chunking import chunk_blocks
from app.ingestion.extract import ExtractionError, extract
from app.ingestion.tabular import format_value, merge_refs, to_number
from app.ingestion.validation import UploadRejected, validate_upload
from tests.conftest import upload


def workbook_bytes(cached: bool = True) -> bytes:
    """A small model laid out like a typical forecast: title, header row, formula rows, groups."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Model"
    ws["A1"] = "Operating forecast"
    ws["A2"] = "Illustrative | AUD"
    ws.append([])
    ws["A4"], ws["B4"], ws["C4"] = "Metric", 2030, 2031
    ws["A5"], ws["B5"], ws["C5"] = "Visits", 1000, 1200
    ws["A6"], ws["B6"], ws["C6"] = "Price", 25, 25
    ws["A7"], ws["B7"], ws["C7"] = "Revenue", "=B5*B6", "=C5*C6"
    ws["A9"] = "Capital costs"
    ws["A10"], ws["B10"] = "Building", 500000
    ws["A11"], ws["B11"] = "Fit-out", 0.25
    ws["B11"].number_format = "0%"
    ws["A13"] = "Values are indicative only and exclude tax."
    other = wb.create_sheet("Inputs")
    other["A1"], other["B1"] = "Growth rate", 0.05
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    if not cached:
        return data
    # openpyxl cannot calculate formulas; write the cached results like Excel would.
    import re
    import zipfile

    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            content = src.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = content.decode()
                text = re.sub(r'(<c r="B7"[^>]*>)<f>([^<]+)</f><v\s*/?>(</v>)?', r"\1<f>\2</f><v>25000</v>", text)
                text = re.sub(r'(<c r="C7"[^>]*>)<f>([^<]+)</f><v\s*/?>(</v>)?', r"\1<f>\2</f><v>30000</v>", text)
                content = text.encode()
            dst.writestr(item, content)
    return out.getvalue()


CSV = b"year,visits,avg_spend,note\n2022,100,50,survey\n2023,120,,survey\n2024,150,60,survey\n"


def texts(doc):
    return [b.text for b in doc.blocks]


def test_xlsx_rows_keep_headers_ranges_and_formulas():
    doc = extract("model.xlsx", workbook_bytes())
    lines = texts(doc)
    assert lines[0] == "Sheet Model: Operating forecast"
    assert "Visits [Model!A5:C5]: 2030 = 1,000; 2031 = 1,200" in lines
    revenue = next(t for t in lines if t.startswith("Revenue"))
    assert "2030 = 25,000" in revenue and "formula in B7: =B5*B6" in revenue
    assert "Capital costs › Building [Model!A10:B10]: 500,000" in lines
    assert "Capital costs › Fit-out [Model!A11:B11]: 25%" in lines
    assert any(t.startswith("Note [Model!A13]") for t in lines)
    assert "Sheet Inputs" in lines and "Growth rate [Inputs!A1:B1]: 0.05" in lines
    assert doc.data_summary == "2 sheets, 2 formulas"
    cells = doc.structured["sheets"][0]["cells"]
    assert cells["B7"] == {"v": 25000, "f": "=B5*B6", "fmt": "General"}


def test_xlsx_formula_without_cached_value_is_reported_not_guessed():
    doc = extract("model.xlsx", workbook_bytes(cached=False))
    revenue = next(t for t in texts(doc) if t.startswith("Revenue"))
    assert "(not calculated in the file)" in revenue
    assert any("2 formula cells have no calculated value" in n and "Model!B7" in n for n in doc.quality_notes)


def test_csv_rows_missing_values_and_constant_columns():
    doc = extract("stats.csv", CSV)
    lines = texts(doc)
    assert "Table columns [row 1]: year | visits | avg_spend | note" in lines
    assert "Row 3 (year 2023): visits = 120; avg_spend = (blank: value missing)" in lines
    assert "Column note has the same value in every row: survey" in lines
    assert any("avg_spend is blank in row 3 (year 2023)" in n and "not zero" in n for n in doc.quality_notes)
    assert doc.structured["rows"][1] == [2023, 120, None, "survey"]
    assert doc.data_summary == "3 rows × 4 columns, 1 blank cell"


def test_csv_delimiter_and_encoding_are_detected():
    data = "Région;Montant\nNord;1 200\nSud;950\n".encode("cp1252")
    doc = extract("data.csv", data)
    assert doc.structured["delimiter"] == ";" and doc.structured["columns"] == ["Région", "Montant"]
    assert doc.structured["rows"] == [["Nord", 1200], ["Sud", 950]]


def test_csv_needs_data_rows():
    with pytest.raises(ExtractionError):
        extract("empty.csv", b"only,a,header\n")


def test_chunks_carry_merged_cell_ranges():
    chunks = chunk_blocks(extract("model.xlsx", workbook_bytes()).blocks, size=4000)
    model = [c for c in chunks if c.section == "Sheet Model: Operating forecast"]
    assert model[0].cell_range == "Model!A2:C13"
    assert merge_refs(["row 2", "row 3", "row 6"]) == "rows 2-6"
    assert merge_refs(["row 1", "rows 2-6", "row 4"]) == "rows 1-6"
    csv_chunks = chunk_blocks(extract("stats.csv", CSV).blocks, size=4000)
    assert csv_chunks[0].section == "Data table: 3 rows" and csv_chunks[0].cell_range == "rows 1-4"
    assert merge_refs(["S!B8:G8", "S!B9:G9", "T!A1"]) == "S!B8:G9; T!A1"


def test_number_helpers():
    assert to_number("1,200") == 1200 and to_number("$84") == 84 and to_number("12.5%") == 0.125
    assert to_number("n/a") == "n/a"
    assert format_value(2029) == "2029" and format_value(1500000) == "1,500,000" and format_value(None) == "(blank)"


def test_validation_of_spreadsheets():
    assert validate_upload("m.xlsx", workbook_bytes()) == ("m.xlsx", "xlsx")
    assert validate_upload("d.csv", CSV) == ("d.csv", "csv")
    with pytest.raises(UploadRejected):
        validate_upload("fake.xlsx", b"%PDF-1.4 not a workbook")
    with pytest.raises(UploadRejected):
        validate_upload("bin.csv", b"\x00\x01binary")
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", "<x/>")
        z.writestr("xl/vbaProject.bin", b"macro")
    with pytest.raises(UploadRejected, match="macros"):
        validate_upload("macro.xlsx", buf.getvalue())


def test_spreadsheet_upload_is_cited_by_cell_range(client, auth, tmp_path):
    path = tmp_path / "Capital_Model.xlsx"
    path.write_bytes(workbook_bytes())
    doc_id = upload(client, auth, path)
    doc = client.get(f"/api/documents/{doc_id}", headers=auth).json()
    assert doc["file_type"] == "xlsx" and doc["data_summary"] == "2 sheets, 2 formulas"
    assert "structured" not in doc
    assert any(c["cell_range"] and c["cell_range"].startswith("Model!") for c in doc["chunks"])

    csv_path = tmp_path / "Visitor_Stats.csv"
    csv_path.write_bytes(CSV)
    upload(client, auth, csv_path)
    listed = {d["filename"]: d for d in client.get("/api/documents", headers=auth).json()}
    assert listed["Visitor_Stats.csv"]["quality_notes"]

    answer = client.post("/api/ask", json={"question": "Summarise the operating forecast"}, headers=auth).json()
    locations = [c["location"] for c in answer["citations"]]
    assert any("Model!" in loc for loc in locations), answer
