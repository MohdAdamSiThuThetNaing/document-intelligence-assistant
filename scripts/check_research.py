"""Check the live ABS Data API from this machine (no Gemini call, no database).

    python scripts/check_research.py "estimated resident population LGA" Toowoomba

Searches dataflow names, reads the best dataflow's structure, builds a data key for the place
and prints the latest observations, exactly as the research agent does.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.research import abs as abs_api  # noqa: E402
from app.research.agent import render_series  # noqa: E402


def main() -> int:
    terms = sys.argv[1] if len(sys.argv) > 1 else "estimated resident population LGA"
    place = sys.argv[2] if len(sys.argv) > 2 else "Toowoomba"
    flows = abs_api.search_dataflows([terms])
    print(f"Dataflows matching '{terms}':")
    for f in flows:
        print(f"  {f['id']} v{f['version']}: {f['name']}")
    if not flows:
        return 1
    for flow in flows[:5]:
        dims = abs_api.structure(flow)
        print(f"\n{flow['id']} dimensions: " + ", ".join(f"{d.id} ({d.codelist}, {len(d.codes)} codes)" for d in dims))
        key, chosen, problem = abs_api.choose_codes(dims, [place], [terms])
        if problem:
            print(f"  skipped: {problem}")
            continue
        print(f"  key: {key}")
        url, series = abs_api.data(flow, key)
        print(f"  {url}\n")
        series = [s for s in series if s["points"]]
        if not series:
            print("  no observations for this key")
            continue
        print(render_series(flow, series))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
