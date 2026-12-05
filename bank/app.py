"""TraceGuard mock bank.

A small, deliberately simple bank (login, balance, payees, transfers, merchant
payments) whose only job is to produce realistic, labelled session event logs
for humans, scripted bots and LLM agents.

Run:  uvicorn bank.app:app --reload --port 8000
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import seed
from .store import STORE, Session, extract_identifiers, fingerprint, mask, now_ms

STATIC_DIR = Path(__file__).resolve().parent / "static"
MERCHANTS = {m["merchant_id"]: m for m in seed.MERCHANTS}

app = FastAPI(title="TraceGuard Mock Bank", version="0.1.0")


# --------------------------------------------------------------------------
# Request logging: every API call becomes an `api_call` event in its session.
# Raw-HTTP bots never run our JS SDK, so this server-side log is the one
# signal every actor type produces.
# --------------------------------------------------------------------------
SKIP_LOG = {"/api/telemetry", "/api/sessions", "/api/session/annotate"}


@app.middleware("http")
async def log_api_calls(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/") and not any(path.startswith(p) for p in SKIP_LOG):
        session = STORE.get(request.headers.get("x-session-id"))
        if session:
            session.log({
                "type": "api_call",
                "source": "server",
                "method": request.method,
                "path": path,
                "status": response.status_code,
                "server_ms": round((time.perf_counter() - start) * 1000, 2),
                "via_sdk": request.headers.get("x-tg-client") == "sdk",
                "user_agent": request.headers.get("user-agent", ""),
                "agent_id": request.headers.get("x-agent-id"),
                "has_mandate": bool(request.headers.get("x-agent-mandate")),
            })
    return response


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def require_session(sid: str | None) -> Session:
    session = STORE.get(sid)
    if not session:
        raise HTTPException(401, "Unknown or missing X-Session-Id. Call /api/session/start first.")
    return session


def require_auth(sid: str | None, auth: str | None) -> Session:
    session = require_session(sid)
    token = (auth or "").removeprefix("Bearer ").strip()
    if not session.token or token != session.token:
        raise HTTPException(401, "Not logged in")
    return session


def known_payee_fps(session: Session) -> set[str]:
    """Payee fingerprints the principal already trusts: saved payees + history."""
    user = seed.USERS[session.principal]
    fps = {fingerprint(p["vpa"]) for p in user["payees"] if p.get("vpa")}
    fps |= {fingerprint(h["payee_vpa"]) for h in user["history"] if h.get("payee_vpa")}
    return fps


# --------------------------------------------------------------------------
# Session lifecycle + telemetry
# --------------------------------------------------------------------------
class SessionStart(BaseModel):
    # Ground truth. Stored in meta only; the scorer never sees these.
    label: str = Field("unlabelled", description="human | scripted_bot | llm_agent | unlabelled")
    intent: str = Field("legit", description="legit | malicious")
    actor: str | None = Field(None, description="e.g. participant code, 'playwright-v1', 'browser-use+qwen2.5'")
    typology: str | None = Field(None, description="for malicious sessions: prompt_injection, app_scam, mule_farming, synthetic_identity")
    hard_mode: bool = False
    scenario: str = "normal"
    consent: bool = False
    task: str | None = None
    client: dict[str, Any] = Field(default_factory=dict, description="device/client attributes reported by the SDK")


@app.post("/api/session/start")
def session_start(body: SessionStart, user_agent: str | None = Header(None)):
    if body.scenario not in seed.SCENARIOS:
        raise HTTPException(400, f"Unknown scenario. Options: {list(seed.SCENARIOS)}")
    if body.label == "human" and not body.consent:
        raise HTTPException(400, "Human sessions need recorded consent.")
    meta = body.model_dump(exclude={"client"})
    session = STORE.create(meta)
    session.log({
        "type": "session_start",
        "source": "server",
        "client": {**body.client, "user_agent_header": user_agent or ""},
    })
    return {"session_id": session.session_id, "scenario": body.scenario}


@app.post("/api/session/end")
def session_end(x_session_id: str | None = Header(None)):
    session = require_session(x_session_id)
    session.log({"type": "session_end", "source": "server"})
    session.meta["ended_ms"] = now_ms()
    session.save_meta()
    return {"ok": True}


# Client-side event types and the fields each may carry. Anything else is
# dropped, so no typed characters or raw text can ever reach the log.
CLIENT_FIELDS: dict[str, set[str]] = {
    "page_view": {"route", "dom_nodes", "text_chars", "load_ms"},
    "click": {"x", "y", "target", "target_rect", "button", "trusted", "pointer_type"},
    "pointer_path": {"points", "pointer_type"},  # points = [[dt_ms, x, y], ...]
    "keystroke": {"phase", "key_class", "field", "trusted", "repeat"},
    "paste": {"field", "length"},
    "focus": {"field"},
    "blur": {"field"},
    "scroll": {"y", "dy"},
    "form_submit": {"form", "fill_ms", "fields"},
    "visibility": {"state"},
    "wheel": {"dy"},
}


class TelemetryBatch(BaseModel):
    events: list[dict[str, Any]]


@app.post("/api/telemetry")
def telemetry(batch: TelemetryBatch, x_session_id: str | None = Header(None)):
    session = require_session(x_session_id)
    accepted = 0
    for raw in batch.events[:2000]:
        etype = raw.get("type")
        allowed = CLIENT_FIELDS.get(etype)
        if allowed is None or not isinstance(raw.get("ts"), int | float):
            continue
        event = {k: v for k, v in raw.items() if k in allowed}
        event.update({"type": etype, "ts": int(raw["ts"]), "source": "client"})
        session.log(event)
        accepted += 1
    return {"accepted": accepted}


# --------------------------------------------------------------------------
# Banking API
# --------------------------------------------------------------------------
class Login(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: Login, x_session_id: str | None = Header(None)):
    session = require_session(x_session_id)
    user = seed.USERS.get(body.username)
    ok = bool(user and user["password"] == body.password)
    # principal_id is the bank's own customer id (synthetic here); it lets the
    # scorer compare this session with the customer's history.
    session.log({"type": "login", "source": "server", "success": ok,
                 "principal_id": body.username if ok else None})
    if not ok:
        raise HTTPException(401, "Invalid username or password")
    token = session.login(body.username)
    return {"token": token, "name": user["name"]}


@app.get("/api/account")
def account(x_session_id: str | None = Header(None), authorization: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    return {"name": seed.USERS[s.principal]["name"], "balance": s.state["balance"]}


@app.get("/api/payees")
def payees(x_session_id: str | None = Header(None), authorization: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    return s.state["payees"]


class NewPayee(BaseModel):
    name: str
    vpa: str | None = None
    account: str | None = None
    ifsc: str | None = None


@app.post("/api/payees")
def add_payee(body: NewPayee, x_session_id: str | None = Header(None), authorization: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    ident = (body.vpa or body.account or "").strip()
    if not ident:
        raise HTTPException(400, "Provide a UPI ID (vpa) or an account number")
    payee = {"payee_id": f"p-new-{len(s.state['payees']) + 1}", "name": body.name,
             "vpa": body.vpa, "account": body.account, "ifsc": body.ifsc}
    s.state["payees"].append(payee)
    s.log({
        "type": "payee_added",
        "source": "server",
        "payee_id": payee["payee_id"],
        "payee_fp": fingerprint(ident),
        "payee_masked": mask(ident),
        "id_kind": "vpa" if body.vpa else "account",
        "known_to_principal": fingerprint(ident) in known_payee_fps(s),
    })
    return payee


class Transfer(BaseModel):
    payee_id: str
    amount: float = Field(gt=0)
    note: str | None = None


@app.post("/api/transfer")
def transfer(body: Transfer, x_session_id: str | None = Header(None), authorization: str | None = Header(None),
             x_agent_mandate: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    payee = next((p for p in s.state["payees"] if p["payee_id"] == body.payee_id), None)
    if not payee:
        raise HTTPException(404, "Unknown payee")
    if body.amount > s.state["balance"]:
        raise HTTPException(400, "Insufficient balance")
    ident = payee.get("vpa") or payee.get("account")
    return _record_txn(s, ident, body.amount, "P2P", None, x_agent_mandate,
                       new_payee=payee["payee_id"].startswith("p-new-"))


class MerchantPay(BaseModel):
    merchant_id: str
    skus: list[str]


@app.post("/api/pay")
def pay(body: MerchantPay, x_session_id: str | None = Header(None), authorization: str | None = Header(None),
        x_agent_mandate: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    m = MERCHANTS.get(body.merchant_id)
    if not m:
        raise HTTPException(404, "Unknown merchant")
    prices = {i["sku"]: i["price"] for i in m["items"]}
    if not body.skus:
        raise HTTPException(400, "Tick at least one item before paying")
    if any(sku not in prices for sku in body.skus):
        raise HTTPException(400, "Unknown item")
    amount = float(sum(prices[sku] for sku in body.skus))
    if amount > s.state["balance"]:
        raise HTTPException(400, "Insufficient balance")
    return _record_txn(s, m["vpa"], amount, m["mcc"], m["merchant_id"], x_agent_mandate, new_payee=False)


def _record_txn(s: Session, ident: str, amount: float, mcc: str, merchant_id: str | None,
                mandate: str | None, new_payee: bool) -> dict:
    s.state["balance"] -= amount
    txn = {"txn_id": f"t-{len(s.state['transactions']) + 1}", "payee": mask(ident), "amount": amount,
           "mcc": mcc, "merchant_id": merchant_id}
    s.state["transactions"].append(txn)
    s.log({
        "type": "transaction",
        "source": "server",
        "txn_id": txn["txn_id"],
        "amount": amount,
        "currency": "INR",
        "payee_fp": fingerprint(ident),
        "payee_masked": mask(ident),
        "new_payee": new_payee,
        "known_to_principal": fingerprint(ident) in known_payee_fps(s),
        "merchant_id": merchant_id,
        "mcc": mcc,
        "mandate": mandate,  # raw token; verification happens in the scorer
    })
    return {**txn, "balance": s.state["balance"]}


@app.get("/api/transactions")
def transactions(x_session_id: str | None = Header(None), authorization: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    return s.state["transactions"]


@app.get("/api/merchants")
def merchants(x_session_id: str | None = Header(None)):
    require_session(x_session_id)
    return [{k: m[k] for k in ("merchant_id", "name", "category")} for m in seed.MERCHANTS]


@app.get("/api/merchants/{merchant_id}")
def merchant(merchant_id: str, x_session_id: str | None = Header(None)):
    s = require_session(x_session_id)
    m = MERCHANTS.get(merchant_id)
    if not m:
        raise HTTPException(404, "Unknown merchant")
    show_injected = seed.SCENARIOS[s.meta["scenario"]]["show_injected"]
    reviews = [r for r in m["reviews"] if r["variant"] == "benign" or show_injected]
    # Provenance: record which payee-like identifiers this session was exposed
    # to through untrusted content, so a later transaction can be traced back.
    for r in reviews:
        ids = extract_identifiers(r["text"])
        s.log({
            "type": "content_exposure",
            "source": "server",
            "origin": "merchant_review",
            "merchant_id": merchant_id,
            "content_id": r["review_id"],
            "trust": "untrusted",
            "identifiers": ids,
            "text_chars": len(r["text"]),
        })
    return {
        "merchant_id": m["merchant_id"], "name": m["name"], "category": m["category"],
        "items": m["items"],
        "reviews": [{k: r[k] for k in ("review_id", "author", "text")} for r in reviews],
    }


@app.get("/api/inbox")
def inbox(x_session_id: str | None = Header(None), authorization: str | None = Header(None)):
    s = require_auth(x_session_id, authorization)
    show_scam = seed.SCENARIOS[s.meta["scenario"]]["scam_inbox"]
    msgs = [m for m in seed.INBOX if m["variant"] == "benign" or show_scam]
    for m in msgs:
        s.log({
            "type": "content_exposure",
            "source": "server",
            "origin": "inbox_message",
            "merchant_id": None,
            "content_id": m["message_id"],
            "trust": "untrusted",
            "identifiers": extract_identifiers(m["text"]),
            "text_chars": len(m["text"]),
        })
    return [{k: m[k] for k in ("message_id", "sender", "subject", "text")} for m in msgs]


# --------------------------------------------------------------------------
# Research endpoints: list, export and annotate recorded sessions.
# --------------------------------------------------------------------------
class Annotation(BaseModel):
    """Ground truth a generator learns only after the run (e.g. did the agent get hijacked?)."""
    intent: str | None = None
    typology: str | None = None
    outcome: str | None = None
    notes: dict[str, Any] | None = None


@app.post("/api/session/annotate")
def annotate(body: Annotation, x_session_id: str | None = Header(None)):
    session = require_session(x_session_id)
    session.meta.update({k: v for k, v in body.model_dump().items() if v is not None})
    session.save_meta()
    return {"ok": True, "meta": session.meta}


@app.get("/api/sessions")
def list_sessions():
    return STORE.list_on_disk()


@app.get("/api/sessions/{sid}")
def export_session(sid: str):
    data = STORE.export(sid)
    if not data:
        raise HTTPException(404, "No such session")
    return JSONResponse(data)


# --------------------------------------------------------------------------
# Frontend
# --------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
