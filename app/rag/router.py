"""Question routing: which specialist components answer a question.

The orchestrator always searches the documents (retrieval agent). Depending on the question
it also brings in:

- calculations: the finance engine's recalculated scenarios and growth rates (C sources),
  for questions about figures, scenarios, growth or totals;
- analysis: the workspace analysis (A sources): versions, conflicts and missing information;
- external: external research (E sources), only when the question asks for outside context
  such as official statistics, population or benchmarks. External material is never used
  for questions about the project itself unless asked for, so it cannot be mistaken for it.

Rules are transparent keyword rules, applied to the standalone question; the route is
returned with the answer and shown in the UI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

CALCULATION = re.compile(
    r"scenario|downside|upside|base case|sensitiv|growth|cagr|projection|forecast|surplus|revenue|cost|income|"
    r"visits|visitors|spend|return|calculat|what if|increase|decrease|trend|total|average|sum|how much|per year", re.I)
ANALYSIS = re.compile(
    r"conflict|disagree|inconsisten|differ|discrepanc|supersed|replace|version|latest|current|missing|gap|unknown|"
    r"not (yet )?(confirmed|assigned|provided|available)|outstanding|open (item|question)|risk", re.I)
EXTERNAL = re.compile(
    r"\babs\b|official|government statistic|statistic|census|population|resident|demograph|benchmark|national|"
    r"state average|industry|market|external|outside|public data|tourism (research|data)|economy|economic|inflation|"
    r"compare (with|to|against) (the )?(region|state|australia|queensland)", re.I)


@dataclass
class Route:
    calculations: bool = False
    analysis: bool = False
    external: bool = False
    reasons: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        parts = ["Documents"]
        parts += [name for name, on in (("Calculations", self.calculations), ("Document analysis", self.analysis),
                                        ("External research", self.external)) if on]
        return " + ".join(parts)

    def to_dict(self) -> dict:
        return {"label": self.label, "calculations": self.calculations, "analysis": self.analysis,
                "external": self.external, "reasons": self.reasons}


def route(question: str, include_external: bool | None = None) -> Route:
    """include_external: True/False when the user chose; None lets the question decide."""
    r = Route()
    if m := CALCULATION.search(question):
        r.calculations = True
        r.reasons.append(f"figures or scenarios ('{m.group(0)}')")
    if m := ANALYSIS.search(question):
        r.analysis = True
        r.reasons.append(f"versions, conflicts or gaps ('{m.group(0)}')")
    if include_external is True:
        r.external = True
        r.reasons.append("external research included by the user")
    elif include_external is None and (m := EXTERNAL.search(question)):
        r.external = True
        r.reasons.append(f"outside context ('{m.group(0)}')")
    return r
