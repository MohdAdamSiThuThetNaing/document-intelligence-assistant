"""Layout reconstruction for scanned pages.

Plain OCR text loses two things that matter for business documents: table columns (cells of
one row get merged with the next row) and headings (font size is lost). Here Tesseract's word
boxes (`image_to_data`) are used to rebuild the layout from geometry alone:

1. Rows: words whose vertical centres line up form one visual row, even when Tesseract put the
   columns of a table in different text blocks.
2. Cells: inside a row, a horizontal gap much wider than a normal word space starts a new cell.
3. Tables: two or more consecutive rows with several cells whose cells start at the same x
   positions are a table, written as "cell | cell" rows (the same format as native PDF tables).
4. Headings: a short single-cell row whose text is clearly taller than the body text.
5. Paragraphs: the remaining rows, split where the vertical gap is larger than line spacing.

The average word confidence of each page is also returned so low-quality scans can be flagged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median


@dataclass
class Word:
    text: str
    conf: float
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def cy(self) -> float:
        return self.top + self.height / 2


@dataclass
class Row:
    words: list[Word] = field(default_factory=list)
    cells: list[list[Word]] = field(default_factory=list)

    @property
    def top(self) -> int:
        return min(w.top for w in self.words)

    @property
    def bottom(self) -> int:
        return max(w.top + w.height for w in self.words)

    @property
    def height(self) -> float:
        return median(w.height for w in self.words)

    @property
    def cy(self) -> float:
        return median(w.cy for w in self.words)

    def cell_texts(self) -> list[str]:
        return [" ".join(w.text for w in cell) for cell in self.cells]

    @property
    def text(self) -> str:
        return " ".join(self.cell_texts())


@dataclass
class OcrPage:
    items: list[tuple[float, str, str]]  # (y, kind, text): kind is heading | text | table
    confidence: float | None  # mean word confidence, 0-100
    words: int


# Tuning, relative to the body text height so it works at any resolution.
CELL_GAP = 2.5  # a gap wider than this x body height separates cells
HEADING_RATIO = 1.25  # a row this much taller than the body text is a heading
PARAGRAPH_GAP = 0.8  # a vertical gap larger than this x body height starts a paragraph
COLUMN_TOLERANCE = 2.0  # cells start within this x body height of a column position


def words_from_data(data: dict) -> list[Word]:
    words = []
    for i, text in enumerate(data["text"]):
        text = (text or "").strip()
        conf = float(data["conf"][i])
        if not text or conf < 0:
            continue
        words.append(Word(text, conf, int(data["left"][i]), int(data["top"][i]),
                          int(data["width"][i]), int(data["height"][i])))
    return words


def group_rows(words: list[Word]) -> list[Row]:
    rows: list[Row] = []
    for word in sorted(words, key=lambda w: w.cy):
        if rows and abs(word.cy - rows[-1].cy) <= 0.5 * max(word.height, rows[-1].height):
            rows[-1].words.append(word)
        else:
            rows.append(Row([word]))
    return rows


def split_cells(row: Row, body: float) -> None:
    ordered = sorted(row.words, key=lambda w: w.left)
    cells = [[ordered[0]]]
    for prev, word in zip(ordered, ordered[1:]):
        if word.left - prev.right > CELL_GAP * body:
            cells.append([word])
        else:
            cells[-1].append(word)
    row.cells = cells


def _aligned(rows: list[Row], body: float) -> bool:
    """Do the cells of these rows start at shared column positions?"""
    columns: list[float] = []
    for row in rows:
        for cell in row.cells:
            x = cell[0].left
            if not any(abs(x - c) <= COLUMN_TOLERANCE * body for c in columns):
                columns.append(x)
    cells = sum(len(r.cells) for r in rows)
    widest = max(len(r.cells) for r in rows)
    # Few distinct column starts compared with the number of cells means a real grid.
    return len(columns) <= widest + 1 and cells >= 2 * len(rows)


def layout(words: list[Word]) -> OcrPage:
    if not words:
        return OcrPage([], None, 0)
    rows = group_rows(words)
    body = median(r.height for r in rows for _ in r.words)  # weighted by words: body text wins
    for row in rows:
        split_cells(row, body)

    items: list[tuple[float, str, str]] = []
    i = 0
    paragraph: list[Row] = []

    def flush() -> None:
        if paragraph:
            items.append((paragraph[0].top, "text", "\n".join(r.text for r in paragraph)))
            paragraph.clear()

    while i < len(rows):
        row = rows[i]
        # Table: a run of multi-cell rows with aligned columns.
        if len(row.cells) >= 2:
            j = i
            while j + 1 < len(rows) and len(rows[j + 1].cells) >= 2 and rows[j + 1].top - rows[j].bottom < 4 * body:
                j += 1
            run = rows[i:j + 1]
            if len(run) >= 2 and _aligned(run, body):
                flush()
                items.append((run[0].top, "table", "\n".join(" | ".join(r.cell_texts()) for r in run)))
                i = j + 1
                continue
        text = row.text
        if (len(row.cells) == 1 and row.height >= HEADING_RATIO * body and len(text) <= 80
                and not text.endswith((".", ",", ";"))):
            flush()
            items.append((row.top, "heading", text))
            i += 1
            continue
        if paragraph and row.top - paragraph[-1].bottom > PARAGRAPH_GAP * body:
            flush()
        paragraph.append(row)
        i += 1
    flush()

    confidence = sum(w.conf for w in words) / len(words)
    return OcrPage(items, round(confidence, 1), len(words))
