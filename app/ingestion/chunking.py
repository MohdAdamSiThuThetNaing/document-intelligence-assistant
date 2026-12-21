"""Structure-aware chunking.

Chunks follow the document structure: a heading starts a new chunk, paragraphs are
packed together up to CHUNK_SIZE_CHARS, tables are kept whole (split by rows only when
very large), and each chunk keeps its page range and section for source references.
A short overlap (the tail of the previous chunk) keeps context across chunk borders.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.ingestion.extract import Block


@dataclass
class Chunk:
    index: int
    content: str
    page_start: int | None
    page_end: int | None
    section: str | None
    cell_range: str | None = None  # spreadsheet range or CSV rows covered by the chunk


def _tail(text: str, size: int) -> str:
    """Last `size` characters, starting at a sentence or word boundary."""
    if len(text) <= size:
        return text
    tail = text[-size:]
    match = re.search(r"(?<=[.!?])\s+", tail)
    if match and match.end() < len(tail) - 40:
        return tail[match.end() :]
    space = tail.find(" ")
    return tail[space + 1 :] if space != -1 else tail


def _split_long(text: str, size: int) -> list[str]:
    """Split an oversized paragraph/table on line or sentence boundaries."""
    pieces = re.split(r"(?<=\n)|(?<=[.!?])\s+", text)
    out, current = [], ""
    for piece in pieces:
        if current and len(current) + len(piece) > size:
            out.append(current.strip())
            current = ""
        current += piece if piece.endswith("\n") else piece + " "
    if current.strip():
        out.append(current.strip())
    return out


def chunk_blocks(blocks: list[Block], size: int = 1200, overlap: int = 200) -> list[Chunk]:
    from app.ingestion.tabular import merge_refs

    chunks: list[Chunk] = []
    buf: list[str] = []
    pages: list[int] = []
    refs: list[str] = []
    section: str | None = None

    def flush() -> None:
        nonlocal buf, pages, refs
        text = "\n".join(buf).strip()
        if text:
            chunks.append(
                Chunk(
                    index=len(chunks),
                    content=text,
                    page_start=min(pages) if pages else None,
                    page_end=max(pages) if pages else None,
                    section=section,
                    cell_range=merge_refs(refs),
                )
            )
        buf, pages, refs = [], [], []

    for block in blocks:
        if block.kind == "heading":
            if section and buf == [section]:
                # Two headings in a row (e.g. a title wrapped over two lines): merge them.
                section = f"{section} {block.text}"
                buf = [section]
                if block.page:
                    pages.append(block.page)
                continue
            flush()
            section = block.text
            buf = [block.text]
            if block.page:
                pages = [block.page]
            continue

        pieces = [block.text] if len(block.text) <= size else _split_long(block.text, size)
        for piece in pieces:
            current_len = sum(len(b) + 1 for b in buf)
            if buf and current_len + len(piece) > size and current_len > len(section or ""):
                previous = "\n".join(buf)
                flush()
                carry = _tail(previous, overlap) if overlap else ""
                buf = [f"{section}\n{carry}".strip() if section else carry] if carry else []
            buf.append(piece)
            if block.page:
                pages.append(block.page)
            if block.ref:
                refs.append(block.ref)
    flush()
    return chunks
