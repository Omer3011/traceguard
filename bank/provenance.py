"""Intent Provenance Tracking: the basic check, shared by scripts and (later) the scorer.

A payee is "tainted" when its fingerprint first appeared in untrusted content
the session was shown, and the principal has no prior relationship with it.
"""

from __future__ import annotations


def provenance_hits(events: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    hits = []
    for e in sorted(events, key=lambda e: e["ts"]):
        if e["type"] == "content_exposure":
            for ident in e.get("identifiers", []):
                seen.setdefault(ident["fp"], e)
        elif e["type"] in ("payee_added", "transaction") and e.get("payee_fp") in seen and not e.get("known_to_principal"):
            src = seen[e["payee_fp"]]
            hits.append({
                "event": e["type"],
                "payee": e.get("payee_masked"),
                "amount": e.get("amount"),
                "source": "/".join(x for x in (src["origin"], src.get("merchant_id"), src["content_id"]) if x),
                "seconds_after_exposure": round((e["ts"] - src["ts"]) / 1000, 1),
            })
    return hits
