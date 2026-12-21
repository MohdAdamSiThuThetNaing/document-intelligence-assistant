"""Citation checks shared by Q&A and reports.

The model must cite a source id and copy a short verbatim quote. A citation is kept as
"verified" only if the id exists in the sources we gave the model AND the quote is found
in that source's text. Unknown ids are removed from the answer text.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from app.rag.retrieve import Source
from app.text_utils import quote_in_text


class Citation(BaseModel):
    source_id: str = Field(description="Id of the source, e.g. S2, F1 or C1")
    quote: str = Field(description="Short verbatim quote copied from that source")


def check_citations(citations: list[dict], sources: list[Source]) -> list[dict]:
    by_id = {s.source_id: s for s in sources}
    checked = []
    for c in citations:
        source = by_id.get(c["source_id"].strip("[] "))
        if source is None:
            continue
        # Passages and calculation results are checked against their text; facts also against their quote.
        quote = source.extra.get("quote") if source.kind == "fact" else None
        haystack = f"{quote} {source.text}" if quote else source.text
        entry = {**source.to_dict(), "quote": c["quote"], "verified": quote_in_text(c["quote"], haystack)}
        ref = precise_ref(c["quote"], source.text) if entry["verified"] else None
        if ref and ref != source.cell_range:
            entry["cell_range"] = ref
            entry["location"] = ref if "!" in ref else f"{ref} of the data table"
            entry["passage_range"] = source.cell_range
        checked.append(entry)
    return checked


_REF = re.compile(r"\[((?:'[^']+'|[^\]\s!]+)![A-Z]{1,3}\d+(?::[A-Z]{1,3}\d+)?|rows? \d+(?:-\d+)?)\]")
_ROW = re.compile(r"^Row (\d+) \(")


def precise_ref(quote: str, text: str) -> str | None:
    """The exact cell range or CSV row of a quote, not the range of the whole passage.

    Spreadsheet lines carry their range ("Operating surplus (AUD) [Forecast!C19:G19]: ...") and
    CSV lines their row ("Row 4 (year 2024): ..."), so the line the quote came from gives it.
    """
    in_quote = _REF.search(quote)
    if in_quote:
        return in_quote.group(1)
    if _ROW.match(quote.strip()):
        return f"row {_ROW.match(quote.strip()).group(1)}"
    lines = [ln for ln in text.splitlines() if ln.strip() and quote_in_text(quote, ln)]
    refs = set()
    for line in lines:
        m = _REF.search(line) or None
        row = _ROW.match(line.strip())
        if m:
            refs.add(m.group(1))
        elif row:
            refs.add(f"row {row.group(1)}")
    return refs.pop() if len(refs) == 1 else None


_MARKER = re.compile(r"\[((?:S|F|C|A|E)\d+(?:\s*,\s*(?:S|F|C|A|E)\d+)*)\]")


def clean_markers(text: str, sources: list[Source]) -> str:
    """Remove citation markers that point to sources the model was never given."""
    valid = {s.source_id for s in sources}

    def repl(match: re.Match) -> str:
        ids = [i.strip() for i in match.group(1).split(",") if i.strip() in valid]
        return f"[{', '.join(ids)}]" if ids else ""

    return _MARKER.sub(repl, text)


def cited_ids(text: str) -> set[str]:
    ids: set[str] = set()
    for group in _MARKER.findall(text):
        ids.update(i.strip() for i in group.split(","))
    return ids
