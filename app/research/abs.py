"""Australian Bureau of Statistics (ABS) Data API client (free, no key).

The API follows the SDMX 2.1 standard (https://data.api.abs.gov.au/rest/):
- dataflow list:   /rest/dataflow?detail=allstubs                        (XML)
- structure:       /rest/datastructure/ABS/{id}?references=codelist       (XML: dimensions + codelists)
- data:            /rest/data/ABS,{id},{version}/{key}?format=jsondata    (SDMX-JSON)

A data key has one part per dimension, in dimension order, joined by "."; "+" joins several
codes and an empty part means all codes (e.g. "ERP..36910.A").

Nothing here is specific to one dataset: dataflows are found by their names, the geography
dimension by its codelist, and codes by their labels.
"""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from app.research.http import FetchFailed, fetch

BASE = "https://data.api.abs.gov.au/rest"
_dataflow_cache: tuple[float, list[dict]] | None = None
CACHE_SECONDS = 24 * 3600
GEO_HINTS = ("LGA", "ASGS", "REGION", "STATE", "SA2", "SA3", "SA4", "GCCSA", "TR_", "TOURISM", "SUA", "UCL")
TOTAL_WORDS = ("total", "all ages", "persons", "all persons", "all industries", "all groups")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _name(element) -> str:
    for child in element:
        if _local(child.tag) == "Name" and child.get("{http://www.w3.org/XML/1998/namespace}lang", "en") == "en":
            return " ".join((child.text or "").split())
    for child in element:
        if _local(child.tag) == "Name":
            return " ".join((child.text or "").split())
    return element.get("id", "")


def parse_dataflows(xml: str) -> list[dict]:
    root = ET.fromstring(xml)
    return [{"id": el.get("id"), "agency": el.get("agencyID", "ABS"), "version": el.get("version"), "name": _name(el)}
            for el in root.iter() if _local(el.tag) == "Dataflow" and el.get("id")]


def dataflows() -> list[dict]:
    global _dataflow_cache
    if _dataflow_cache and time.time() - _dataflow_cache[0] < CACHE_SECONDS:
        return _dataflow_cache[1]
    flows = parse_dataflows(fetch(f"{BASE}/dataflow?detail=allstubs").text())
    _dataflow_cache = (time.time(), flows)
    return flows


# ABS names use both the abbreviation and the full words ("ERP by LGA" vs "Estimated resident
# population ... Local Government Area"), so each is matched as the other too.
ABBREVIATIONS = {
    "erp": "estimated resident population",
    "lga": "local government area",
    "cpi": "consumer price index",
    "sa2": "statistical area level 2",
    "gccsa": "greater capital city statistical area",
}


def _words(text: str) -> set[str]:
    words = {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}
    for abbr, full in ABBREVIATIONS.items():
        full_words = set(full.split()) - {"by", "of"}
        if abbr in words:
            words |= {w for w in full_words if len(w) > 2}
        elif full_words <= words:
            words.add(abbr)
    return words


def search_dataflows(terms: list[str], limit: int = 8) -> list[dict]:
    """Dataflows whose names share the most words with the search terms; newer editions first."""
    wanted = set().union(*(_words(t) for t in terms)) if terms else set()
    scored = []
    for flow in dataflows():
        name_words = _words(f"{flow['name']} {flow['id'].replace('_', ' ')}")
        overlap = len(wanted & name_words)
        if overlap:
            years = [int(y) for y in re.findall(r"(?:19|20)\d\d", f"{flow['id']} {flow['name']}")]
            scored.append((overlap, max(years) if years else 0, flow))
    scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
    return [flow for _, _, flow in scored[:limit]]


@dataclass
class Dimension:
    id: str
    position: int
    codelist: str | None
    codes: list[dict] = field(default_factory=list)  # [{"id", "name"}]

    @property
    def is_geography(self) -> bool:
        ref = f"{self.id} {self.codelist or ''}".upper()
        return any(h in ref for h in GEO_HINTS)


def parse_structure(xml: str) -> list[Dimension]:
    root = ET.fromstring(xml)
    codelists = {}
    for cl in root.iter():
        if _local(cl.tag) == "Codelist":
            codelists[cl.get("id")] = [{"id": c.get("id"), "name": _name(c)} for c in cl if _local(c.tag) == "Code"]
    dims, seen = [], set()
    for el in root.iter():
        # Only dimension definitions: elements named Dimension that carry an id. (Attribute
        # relationships and constraints also contain <Dimension> elements, as references.)
        if _local(el.tag) != "Dimension" or not el.get("id") or el.get("id") in seen:
            continue
        seen.add(el.get("id"))
        ref = None
        for enum in el.iter():
            if _local(enum.tag) == "Enumeration":
                ref = next((r.get("id") for r in enum if _local(r.tag) == "Ref"), None)
        dims.append(Dimension(el.get("id"), int(el.get("position") or len(dims) + 1), ref, codelists.get(ref, [])))
    return sorted(dims, key=lambda d: d.position)


def structure(flow: dict) -> list[Dimension]:
    return parse_structure(fetch(f"{BASE}/datastructure/{flow['agency']}/{flow['id']}?references=codelist").text())


def choose_codes(dims: list[Dimension], places: list[str], terms: list[str]) -> tuple[str, dict, str | None]:
    """Build a data key. Geography: the dimension whose code labels match a place (a dimension
    named like geography but without such codes, e.g. REGION_TYPE, is treated as an ordinary
    one). Frequency: annual, else quarterly. Others: the total/all code if there is one, codes
    matching the search terms, otherwise all codes (empty key part)."""
    wanted = set().union(*(_words(t) for t in terms)) if terms else set()
    place_matches = {}
    if places:
        for dim in dims:
            if dim.is_geography:
                picked = [c for c in dim.codes if any(p.lower() in c["name"].lower() for p in places)]
                if picked:
                    place_matches[dim.id] = picked
    problem = None
    if places and not place_matches and any(d.is_geography for d in dims):
        problem = f"No region code matches {', '.join(places)}."
    parts, chosen = [], {}
    for dim in dims:
        codes = dim.codes
        if dim.id in place_matches:
            picked = place_matches[dim.id]
        elif dim.is_geography and place_matches:
            # e.g. REGION_TYPE next to the matched LGA: any value (the place already fixes it).
            picked = []
        elif len(codes) == 1:
            picked = codes
        elif "FREQ" in f"{dim.id} {dim.codelist or ''}".upper():
            picked = [c for c in codes if c["id"] == "A"] or [c for c in codes if c["id"] == "Q"]
        else:
            totals = [c for c in codes if c["name"].lower() in TOTAL_WORDS or c["name"].lower().startswith(TOTAL_WORDS)]
            matching = [c for c in codes if wanted & _words(c["name"])]
            picked = totals[:1] or matching[:5]
        picked = picked[:5]
        chosen[dim.id] = picked
        parts.append("+".join(c["id"] for c in picked))
    return ".".join(parts), chosen, problem


def parse_jsondata(payload: dict) -> list[dict]:
    """SDMX-JSON to series: [{"labels": {dim: label}, "points": [(period, value)]}]."""
    data = payload.get("data") or {}
    structure_ = data.get("structure") or (data.get("structures") or [{}])[0]
    series_dims = structure_.get("dimensions", {}).get("series", [])
    obs_dims = structure_.get("dimensions", {}).get("observation", [])
    periods = [v.get("id") or v.get("name") for v in (obs_dims[0]["values"] if obs_dims else [])]
    out = []
    for key, series in ((data.get("dataSets") or [{}])[0].get("series") or {}).items():
        labels = {}
        for i, index in enumerate(key.split(":")):
            if i < len(series_dims):
                dim = series_dims[i]
                value = dim["values"][int(index)]
                labels[dim.get("name") or dim["id"]] = value.get("name") or value.get("id")
        points = []
        for obs_index, values in sorted(series.get("observations", {}).items(), key=lambda kv: int(kv[0])):
            if values and values[0] is not None:
                points.append((periods[int(obs_index)], values[0]))
        # Observation order is the API's (newest first with lastNObservations): sort by period.
        points.sort(key=lambda p: str(p[0]))
        out.append({"labels": labels, "points": points})
    return out


def data(flow: dict, key: str, last_n: int = 10) -> tuple[str, list[dict]]:
    url = (f"{BASE}/data/{flow['agency']},{flow['id']},{flow['version']}/{key or 'all'}"
           f"?format=jsondata&lastNObservations={last_n}")
    try:
        return url, parse_jsondata(json.loads(fetch(url).text()))
    except FetchFailed as exc:
        if "HTTP 404" in str(exc):  # the SDMX API answers 404 when the key matches no data
            return url, []
        raise
