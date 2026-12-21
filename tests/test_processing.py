from app.ingestion.chunking import chunk_blocks
from app.ingestion.extract import Block, ExtractionError, extract, normalise_text
from app.text_utils import quote_in_text
from tests.conftest import SAMPLES

import pytest


def test_docx_extracts_headings_and_tables():
    doc = extract("a.docx", (SAMPLES / "Document_A_Original_Project_Proposal.docx").read_bytes())
    assert doc.method == "native"
    kinds = {b.kind for b in doc.blocks}
    assert {"heading", "paragraph", "table"} <= kinds
    table = next(b for b in doc.blocks if b.kind == "table")
    assert "Construction | 1,850,000" in table.text
    assert table.section == "2. Budget"


def test_scanned_pdf_is_read_with_ocr():
    doc = extract("b.pdf", (SAMPLES / "Document_B_Approved_Project_Update.pdf").read_bytes())
    assert doc.ocr_pages == [1] and doc.method == "ocr"
    text = doc.full_text()
    assert "2,980,000" in text and "David Chen" in text
    assert any(b.section == "3. Revised schedule" for b in doc.blocks)


def test_native_pdf_keeps_table_rows():
    doc = extract("c.pdf", (SAMPLES / "Document_C_Project_Risk_Register.pdf").read_bytes())
    assert doc.ocr_pages == []
    table = next(b for b in doc.blocks if b.kind == "table")
    assert "R2 | Construction cost escalation | Medium | High" in table.text
    assert all(b.page == 1 for b in doc.blocks)


def test_unsupported_and_broken_files():
    with pytest.raises(ExtractionError):
        extract("notes.txt", b"hello")
    with pytest.raises(ExtractionError):
        extract("broken.pdf", b"%PDF-1.4 not really a pdf")


def test_normalise_text_fixes_hyphenation_and_spacing():
    assert normalise_text("con-\nstruction   costs\u00a0rise") == "construction costs rise"


def test_chunks_respect_headings_size_and_pages():
    blocks = [Block("1. Budget", page=1, kind="heading")]
    blocks += [Block(f"Sentence number {i} about the budget. " * 5, page=1 + i // 4, section="1. Budget") for i in range(12)]
    blocks.append(Block("2. Schedule", page=4, kind="heading"))
    blocks.append(Block("Completion in March 2028.", page=4, section="2. Schedule"))
    chunks = chunk_blocks(blocks, size=600, overlap=100)
    assert all(len(c.content) <= 800 for c in chunks)
    assert chunks[-1].section == "2. Schedule" and chunks[-1].page_start == 4
    budget = [c for c in chunks if c.section == "1. Budget"]
    assert len(budget) > 1 and budget[1].content.startswith("1. Budget")  # heading carried as context
    assert budget[0].page_start == 1 and budget[-1].page_end == 3


def test_quote_verification():
    text = "The approved total project budget is AUD 2,980,000. This is an increase."
    assert quote_in_text("approved total project budget is AUD 2,980,000", text)
    assert quote_in_text("approved total project budgct is AUD 2,980,000", text)  # OCR typo tolerated
    assert not quote_in_text("the budget is five million dollars", text)
