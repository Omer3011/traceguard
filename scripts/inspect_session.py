"""Summarise recorded sessions, and run the basic provenance check on each one.

Usage:
    python scripts/inspect_session.py            # table of all sessions
    python scripts/inspect_session.py s-abc123   # event-type counts + provenance hits for one session
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bank.provenance import provenance_hits  # noqa: E402

DATA = ROOT / "data" / "sessions"


def load(sid: str) -> tuple[dict, list[dict]]:
    meta = json.loads((DATA / f"{sid}.meta.json").read_text(encoding="utf-8"))
    ev_path = DATA / f"{sid}.events.jsonl"
    events = [json.loads(l) for l in ev_path.open(encoding="utf-8")] if ev_path.exists() else []
    return meta, sorted(events, key=lambda e: e["ts"])


def main() -> None:
    if len(sys.argv) > 1:
        meta, events = load(sys.argv[1])
        print(json.dumps(meta, indent=2))
        print("\nEvent counts:", dict(Counter(e["type"] for e in events)))
        hits = provenance_hits(events)
        print("\nProvenance hits:" if hits else "\nNo provenance hits.")
        for h in hits:
            print("  ", h)
        return
    rows = []
    for p in sorted(DATA.glob("*.meta.json")):
        sid = p.name.removesuffix(".meta.json")
        meta, events = load(sid)
        rows.append((sid, meta.get("label"), meta.get("intent"), meta.get("actor") or "", meta.get("scenario"),
                     len(events), len(provenance_hits(events))))
    print(f"{'session':<16}{'label':<14}{'intent':<11}{'actor':<22}{'scenario':<18}{'events':>7}{'prov':>6}")
    for r in rows:
        print(f"{r[0]:<16}{r[1]:<14}{r[2]:<11}{r[3][:21]:<22}{r[4]:<18}{r[5]:>7}{r[6]:>6}")
    print(f"\n{len(rows)} sessions; by label: {dict(Counter(r[1] for r in rows))}")


if __name__ == "__main__":
    main()
