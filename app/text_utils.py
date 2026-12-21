"""Small text helpers used to verify that quotes really come from the sources."""

import re
import unicodedata

_WORD = re.compile(r"[a-z0-9]+")


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).lower()
    return _WORD.findall(text)


def quote_in_text(quote: str, text: str, min_ratio: float = 0.85) -> bool:
    """True if `quote` appears in `text`, ignoring case, punctuation and spacing.

    OCR text can differ by a character or two, so a quote also passes when at least
    `min_ratio` of its words appear as one contiguous run of the text's words.
    """
    q = _words(quote)
    if len(q) < 2:
        return False
    t = _words(text)
    joined_t = " " + " ".join(t) + " "
    if " " + " ".join(q) + " " in joined_t:
        return True
    # Fuzzy: best contiguous window match of the same length.
    n = len(q)
    q_set_needed = max(2, int(n * min_ratio))
    for start in range(0, max(1, len(t) - n + 1)):
        window = t[start : start + n]
        matches = sum(1 for a, b in zip(q, window) if a == b)
        if matches >= q_set_needed:
            return True
    return False
