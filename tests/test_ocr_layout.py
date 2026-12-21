"""Scanned-page layout: table cells, headings and paragraphs rebuilt from OCR word boxes."""

import io

import pymupdf

from app.ingestion.extract import extract
from app.ingestion.ocr_layout import Word, layout


def line(y, *cells, height=20, x=100):
    """Words for one visual row; each cell starts at the given x (or right after the previous)."""
    words = []
    for cell in cells:
        if isinstance(cell, tuple):
            x, cell = cell
        for token in cell.split():
            words.append(Word(token, 95, x, y, 12 * len(token), height))
            x += 12 * len(token) + 8
    return words


def test_table_cells_headings_and_paragraphs_from_word_boxes():
    words = (
        line(50, "Budget summary", height=32)
        + line(110, "The committee approved the revised budget for the first stage.")
        + line(135, "It replaces the earlier estimate.")
        + line(200, "Item", (600, "AUD"))
        + line(240, "Design", (600, "1,200"))
        + line(280, "Construction works", (600, "8,400"))
        + line(320, "Total", (600, "9,600"))
        + line(400, "Next steps", height=32)
        + line(460, "Confirm funding before tender.")
    )
    page = layout(words)
    kinds = [k for _, k, _ in page.items]
    assert kinds == ["heading", "text", "table", "heading", "text"]
    assert page.items[0][2] == "Budget summary"
    assert page.items[1][2] == ("The committee approved the revised budget for the first stage.\n"
                                "It replaces the earlier estimate.")
    assert page.items[2][2] == "Item | AUD\nDesign | 1,200\nConstruction works | 8,400\nTotal | 9,600"
    assert page.confidence == 95


def test_a_single_wide_row_is_not_a_table():
    words = line(100, "Synthetic exercise", (900, "1")) + line(126, "Body text continues here.")
    assert [k for _, k, _ in layout(words).items] == ["text"]


def test_columns_split_by_tesseract_into_separate_blocks_still_form_rows():
    # Same rows, but the right-hand column's words arrive first (as separate OCR blocks do).
    right = line(200, (600, "24")) + line(240, (600, "10"))
    left = line(201, "Stadium") + line(241, "Indoor sports")
    page = layout(right + left)
    assert page.items[0] == (200, "table", "Stadium | 24\nIndoor sports | 10")


def scanned_pdf() -> bytes:
    """A PDF page with a heading, paragraph and table, saved as an image only (no text layer)."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 90), "Approved allowance", fontsize=20, fontname="hebo")
    page.insert_text((60, 130), "The committee approved the planning allowance below.", fontsize=11)
    rows = [("Component", "AUD million"), ("Stadium", "24"), ("Indoor sports", "10"), ("Total", "34")]
    for i, (a, b) in enumerate(rows):
        y = 180 + i * 28
        page.insert_text((60, y), a, fontsize=11)
        page.insert_text((330, y), b, fontsize=11)
    pix = page.get_pixmap(dpi=200)
    scanned = pymupdf.open()
    target = scanned.new_page(width=595, height=842)
    target.insert_image(target.rect, stream=pix.tobytes("png"))
    buf = io.BytesIO()
    scanned.save(buf)
    return buf.getvalue()


def test_scanned_table_keeps_its_columns():
    doc = extract("scan.pdf", scanned_pdf())
    assert doc.ocr_pages == [1]
    heading = [b for b in doc.blocks if b.kind == "heading"]
    assert heading and heading[0].text == "Approved allowance"
    table = next(b for b in doc.blocks if b.kind == "table")
    assert table.text.splitlines() == ["Component | AUD million", "Stadium | 24", "Indoor sports | 10", "Total | 34"]
    assert table.section == "Approved allowance"
    assert doc.quality_notes and "read with OCR (average word confidence" in doc.quality_notes[0]
