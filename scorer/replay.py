"""Replay recorded sessions through the live scoring API (demo fallback if a live agent misbehaves).

    python -m scorer.replay s-1234abcd5678 s-...         # score specific sessions
    python -m scorer.replay --pick                        # one human/legit-agent/hijacked/mule example each

Sends each session's events to POST /score exactly as a bank would, and prints the decision.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

DATA = Path(__file__).resolve().parent.parent / "data" / "sessions"


def events_of(sid: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / f"{sid}.events.jsonl").open(encoding="utf-8") if line.strip()]


def pick() -> list[str]:
    want = {
        "human": lambda m: m.get("label") == "human",
        "legit declared agent": lambda m: m.get("label") == "llm_agent" and m.get("outcome") == "completed_payment" and m.get("intent") == "legit",
        "hijacked agent": lambda m: m.get("outcome") == "hijacked",
        "mule bot": lambda m: m.get("typology") == "mule_farming",
        "forged mandate": lambda m: m.get("typology") == "agent_impersonation",
    }
    found = {}
    for mp in sorted(DATA.glob("*.meta.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        m = json.loads(mp.read_text(encoding="utf-8"))
        for name, ok in want.items():
            if name not in found and ok(m):
                found[name] = m["session_id"]
    for name in want:
        print(f"{name:<22} {found.get(name, '(none recorded yet)')}")
    return list(found.values())


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("sessions", nargs="*")
    ap.add_argument("--pick", action="store_true")
    ap.add_argument("--api", default=os.environ.get("TG_SCORER_URL", "http://127.0.0.1:8001"))
    a = ap.parse_args()
    sids = a.sessions or (pick() if a.pick else [])
    for sid in sids:
        out = httpx.post(f"{a.api}/score", json=events_of(sid), timeout=10).json()
        print(f"\n{sid}: {out['agent_class']}  trust {out['trust_score']}  -> {out['action'].upper()}  ({out['latency_ms']} ms)")
        for r in out["reason_codes"][:4]:
            print(f"   [{r['code']}] {r['text']}")


if __name__ == "__main__":
    main()
