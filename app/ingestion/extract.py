"""Text extraction for PDF and Word documents (spreadsheets and CSV: see tabular.py).

PDF: PyMuPDF reads the native text layer page by page. A page whose native text is
(almost) empty is treated as scanned: it is rendered to an image and read with Tesseract
OCR. Mixed PDFs (some typed pages, some scanned) are handled page by page.

DOCX: python-docx reads paragraphs and tables in document order. Word files have no
fixed pages, so references use the nearest heading (section) and the block number.
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field

from app.config import get_settings


class ExtractionError(ValueError):
    pass


@dataclass
class Block:
    """A unit of extracted text with its location in the source document."""

    text: str
    page: int | None = None  # 1-based page for PDFs
    section: str | None = None  # nearest heading
    kind: str = "paragraph"  # paragraph | heading | table
    ref: str | None = None  # spreadsheet cell range ("Forecast!B10:G10") or CSV row ("row 4")


@dataclass
class ExtractedDocument:
    file_type: str
    blocks: list[Block]
    page_count: int | None = None
    ocr_pages: list[int] = field(default_factory=list)
    # Spreadsheets and CSV: parsed cells for calculations, a short size summary and data warnings.
    structured: dict | None = None
    data_summary: str | None = None
    quality_notes: list[str] = field(default_factory=list)

    @property
    def method(self) -> str:
        if self.file_type != "pdf" or not self.ocr_pages:
            return "native"
        return "ocr" if len(self.ocr_pages) == self.page_count else "mixed"

    def full_text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)


# --------------------------------------------------------------------------- normalise

_LIGATURES = {"\ufb01": "fi", "\ufb02": "fl", "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'}


def normalise_text(text: str) -> str:
    """Clean extracted/OCR text without changing its meaning."""
    text = unicodedata.normalize("NFKC", text)
    for src, dst in _LIGATURES.items():
        text = text.replace(src, dst)
    text = text.replace("\u00a0", " ").replace("\t", " ")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # re-join words hyphenated across lines
    text = re.sub(r"[ ]{2,}", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_NUMBERED_HEADING = re.compile(r"^\d+(\.\d+)*\.?\s+[A-Z][A-Za-z0-9 &/,()'-]{2,60}$")


def _split_paragraphs(text: str) -> list[str]:
    """Split page text into paragraphs; join single line breaks inside a paragraph.

    Short numbered lines such as "3. Revised schedule" start a new paragraph even without
    a blank line before them (common in OCR output).
    """
    parts = re.split(r"\n\s*\n", text)
    groups: list[list[str]] = []
    for part in parts:
        current: list[str] = []
        for line in (ln.strip() for ln in part.split("\n")):
            if not line:
                continue
            if _NUMBERED_HEADING.match(line) and not line.endswith("."):
                if current:
                    groups.append(current)
                groups.append([line])
                current = []
            else:
                current.append(line)
        if current:
            groups.append(current)

    paragraphs = []
    for lines in groups:
        # Keep list items / "Label: value" rows on their own lines.
        if len(lines) > 1 and all(re.match(r"^([-*\u2022]|\d+[.)]|[A-Z][\w /&-]{0,40}:)", ln) for ln in lines[1:]):
            paragraphs.append("\n".join(lines))
        else:
            paragraphs.append(" ".join(lines))
    return paragraphs


_HEADING = re.compile(r"^(\d+(\.\d+)*\.?\s+)?[A-Z][A-Za-z0-9 &/,()'-]{2,70}$")


def _looks_like_heading(paragraph: str, numbered_only: bool = False) -> bool:
    """Heuristic heading detection.

    OCR output loses font sizes, so for scanned pages only numbered headings
    ("3. Revised schedule", "R-01 ...") count; otherwise table rows such as
    "Approved budget AUD 120,000" would be mistaken for headings.
    """
    if "\n" in paragraph or len(paragraph) > 80 or paragraph.endswith((".", ",", ";", ":")):
        return False
    if _NUMBERED_HEADING.match(paragraph) or re.match(r"^[A-Z]{1,3}-\d{1,3}\s+[A-Z]", paragraph):
        return True
    if numbered_only or re.search(r"\d[\d,.]*\d|\$|AUD|USD", paragraph):
        return False
    return bool(_HEADING.match(paragraph))


# --------------------------------------------------------------------------- PDF


def _ocr_page(page):  # page: pymupdf.Page -> OcrPage
    """OCR a scanned page and rebuild its layout (rows, table cells, headings) from word boxes."""
    import pytesseract
    from PIL import Image

    from app.ingestion.ocr_layout import layout, words_from_data

    settings = get_settings()
    pix = page.get_pixmap(dpi=settings.ocr_dpi)
    image = Image.open(io.BytesIO(pix.tobytes("png")))
    data = pytesseract.image_to_data(image, config="--psm 3", output_type=pytesseract.Output.DICT)
    return layout(words_from_data(data))


def _native_page_items(page) -> list[tuple[float, str, str]]:
    """Layout-aware native extraction: tables as rows, other text as layout blocks.

    Returns (y_position, kind, text) items in reading order.
    """
    items: list[tuple[float, str, str]] = []
    table_rects = []
    try:
        tables = page.find_tables().tables
    except Exception:  # noqa: BLE001 - table detection is best effort
        tables = []
    for table in tables:
        rows = []
        for row in table.extract():
            cells = [normalise_text(c or "").replace("\n", " ") for c in row]
            if any(cells):
                rows.append(" | ".join(c for c in cells))
        if rows:
            table_rects.append(table.bbox)
            items.append((table.bbox[1], "table", "\n".join(rows)))

    def inside_table(rect) -> bool:
        x0, y0, x1, y1 = rect
        return any(x0 >= t[0] - 2 and y0 >= t[1] - 2 and x1 <= t[2] + 2 and y1 <= t[3] + 2 for t in table_rects)

    for x0, y0, x1, y1, text, _no, block_type in page.get_text("blocks", sort=True):
        if block_type != 0 or not text.strip() or inside_table((x0, y0, x1, y1)):
            continue
        items.append((y0, "text", text))
    items.sort(key=lambda item: item[0])
    return items


def extract_pdf(data: bytes) -> ExtractedDocument:
    import pymupdf

    settings = get_settings()
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise ExtractionError("This file is not a readable PDF.") from exc
    if pdf.needs_pass:
        raise ExtractionError("Password-protected PDFs are not supported.")

    blocks: list[Block] = []
    ocr_pages: list[int] = []
    notes: list[str] = []
    section: str | None = None
    for index, page in enumerate(pdf, start=1):
        if len(page.get_text("text").strip()) < settings.ocr_min_chars:
            # Scanned page: no usable text layer, so read the rendered image with OCR.
            ocr = _ocr_page(page)
            items = ocr.items
            ocr_pages.append(index)
            if ocr.confidence is not None:
                quality = "" if ocr.confidence >= settings.ocr_low_confidence else (
                    " This is low: check figures from this page against the original.")
                notes.append(f"Page {index} was read with OCR (average word confidence {ocr.confidence:.0f}%).{quality}")
        else:
            items = _native_page_items(page)
        for _y, kind, raw in items:
            text = normalise_text(raw)
            if not text:
                continue
            if kind == "table":
                blocks.append(Block(text, page=index, section=section, kind="table"))
                continue
            if kind == "heading":  # OCR layout found it by text height
                section = " ".join(text.split())
                blocks.append(Block(section, page=index, section=section, kind="heading"))
                continue
            for paragraph in _split_paragraphs(text):
                if _looks_like_heading(paragraph, numbered_only=index in ocr_pages):
                    section = paragraph
                    blocks.append(Block(paragraph, page=index, section=section, kind="heading"))
                else:
                    blocks.append(Block(paragraph, page=index, section=section))
    page_count = pdf.page_count
    pdf.close()
    if not blocks:
        raise ExtractionError("No text could be extracted from this PDF (even with OCR).")
    return ExtractedDocument("pdf", blocks, page_count=page_count, ocr_pages=ocr_pages, quality_notes=notes)


# --------------------------------------------------------------------------- DOCX


def _iter_docx_blocks(document):
    """Yield paragraphs and tables in the order they appear in the Word file."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            yield Paragraph(child, document)
        elif tag == "tbl":
            yield Table(child, document)


def _table_to_text(table) -> str:
    rows = []
    for row in table.rows:
        cells = []
        for cell in row.cells:
            value = normalise_text(cell.text)
            if value and (not cells or cells[-1] != value):  # skip merged-cell repeats
                cells.append(value)
        if cells:
            rows.append(" | ".join(cells))
    return "\n".join(rows)


def extract_docx(data: bytes) -> ExtractedDocument:
    import docx
    from docx.table import Table

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise ExtractionError("This file is not a readable Word (.docx) document.") from exc

    blocks: list[Block] = []
    section: str | None = None
    for item in _iter_docx_blocks(document):
        if isinstance(item, Table):
            text = _table_to_text(item)
            if text:
                blocks.append(Block(text, section=section, kind="table"))
            continue
        text = normalise_text(item.text)
        if not text:
            continue
        style = (item.style.name if item.style is not None else "").lower()
        if style.startswith(("heading", "title")):
            section = text
            blocks.append(Block(text, section=section, kind="heading"))
        else:
            blocks.append(Block(text, section=section))
    if not blocks:
        raise ExtractionError("The Word document is empty.")
    return ExtractedDocument("docx", blocks)


def extract(filename: str, data: bytes) -> ExtractedDocument:
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return extract_pdf(data)
    if name.endswith(".docx"):
        return extract_docx(data)
    if name.endswith(".xlsx"):
        from app.ingestion.tabular import extract_xlsx

        return extract_xlsx(data)
    if name.endswith(".csv"):
        from app.ingestion.tabular import extract_csv

        return extract_csv(data)
    if name.endswith(".doc"):
        raise ExtractionError("Old .doc files are not supported. Save the file as .docx.")
    if name.endswith(".xls"):
        raise ExtractionError("Old .xls files are not supported. Save the file as .xlsx.")
    raise ExtractionError("Supported files: PDF, Word (.docx), Excel (.xlsx) and CSV.")
