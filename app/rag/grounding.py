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
        checked.append(
            {
                **source.to_dict(),
                "quote": c["quote"],
                "verified": quote_in_text(c["quote"], haystack),
            }
        )
    return checked


_MARKER = re.compile(r"\[((?:S|F|C)\d+(?:\s*,\s*(?:S|F|C)\d+)*)\]")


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
