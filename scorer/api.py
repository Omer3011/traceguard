"""TraceGuard scoring API + analyst dashboard.

Run:  uvicorn scorer.api:app --port 8001      (from the traceguard/ folder)

    POST /score                 body: a time-ordered JSON list of events (or {"events": [...]})
                                -> {agent_class, trust_score, action, reason_codes[], latency_ms, ...}
    GET  /api/score/{sid}       score a session recorded by the mock bank
    GET  /api/feed?limit=50     newest recorded sessions with their scores (dashboard feed)
    GET  /                      analyst dashboard
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse

from .engine import MODEL_PATH, Engine

ROOT = Path(__file__).resolve().parent.parent
# Where recorded sessions live. The hosted demo points this at the bundled samples/.
DATA = Path(os.environ.get("TG_DATA_DIR") or ROOT / "data" / "sessions")
STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="TraceGuard scoring API", version="1.0")
_engine: Engine | None = None
_cache: dict[str, tuple[int, dict]] = {}  # sid -> (n_events, result)


def engine() -> Engine:
    global _engine
    if _engine is None:
        if not MODEL_PATH.exists():
            raise HTTPException(503, "No trained model. Run: python -m scorer.train")
        _engine = Engine.load()
    return _engine


def _events(sid: str) -> list[dict]:
    p = DATA / f"{sid}.events.jsonl"
    if not p.exists() or "/" in sid or "\\" in sid:
        raise HTTPException(404, "No such session")
    return [json.loads(line) for line in p.open(encoding="utf-8") if line.strip()]


@app.post("/score")
def score(payload: Any = Body(...)):
    events = payload.get("events") if isinstance(payload, dict) else payload
    if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
        raise HTTPException(422, "Send a JSON list of event objects, or {\"events\": [...]}")
    return engine().score(events)


@app.get("/api/score/{sid}")
def score_recorded(sid: str):
    ev = _events(sid)
    hit = _cache.get(sid)
    if hit and hit[0] == len(ev):
        return hit[1]
    out = engine().score(ev)
    _cache[sid] = (len(ev), out)
    return out


@app.get("/api/feed")
def feed(limit: int = 40):
    metas = sorted(DATA.glob("*.meta.json"), key=lambda p: p.stat().st_mtime, reverse=True)[: max(1, min(limit, 200))]
    rows = []
    for mp in metas:
        meta = json.loads(mp.read_text(encoding="utf-8"))
        sid = meta["session_id"]
        try:
            s = score_recorded(sid)
        except HTTPException:
            continue
        rows.append({**s, "truth": {k: meta.get(k) for k in ("label", "intent", "typology", "outcome", "actor", "task", "scenario")},
                     "created_ms": meta.get("created_ms")})
    return rows


@app.get("/")
def dashboard():
    return FileResponse(STATIC / "dashboard.html")
