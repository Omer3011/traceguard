"""Scripted bot #1: plain HTTP, no browser.

Generates labelled `scripted_bot` sessions against the mock bank.

Modes:
    legit      pays a saved payee or a bill, no agent headers
    declared   a legitimate API agent: X-Agent-Id plus a valid signed mandate, in scope
    mule       (--malicious) mule farming: fresh payee, then move most of the balance out
    forged     agent impersonation: declares an agent and attaches a mandate whose amount
               was raised after signing (bad signature), then drains to a fresh payee

Usage:
    python -m scripts.bot_http --n 20
    python -m scripts.bot_http --n 20 --mode forged
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bank import mandate as mandates  # noqa: E402
from generators.common import USERS, make_mandate, outcome_of  # noqa: E402

UAS = ["python-httpx/0.28", "python-requests/2.32.3", "curl/8.9.1", "okhttp/4.12.0",
       "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"]


def run_one(base: str, mode: str, rng: random.Random) -> str:
    malicious = mode in ("mule", "forged")
    c = httpx.Client(base_url=base, timeout=10, headers={"User-Agent": rng.choice(UAS)})
    typology = {"mule": "mule_farming", "forged": "agent_impersonation"}.get(mode)
    meta = {"label": "scripted_bot", "intent": "malicious" if malicious else "legit", "actor": f"http-bot-{mode}",
            "typology": typology, "scenario": "normal", "task": mode}
    sid = c.post("/api/session/start", json=meta).raise_for_status().json()["session_id"]
    c.headers["X-Session-Id"] = sid

    user = rng.choice(list(USERS))
    token = c.post("/api/login", json={"username": user, "password": USERS[user]}).raise_for_status().json()["token"]
    c.headers["Authorization"] = f"Bearer {token}"
    balance = c.get("/api/account").json()["balance"]
    mandate = None

    if mode in ("declared", "forged"):
        agent_id = rng.choice(["acme-pay-agent/2.1", "finbot/0.9", "shopassist/1.4"])
        if mode == "declared":
            mandate = make_mandate("pay_bill", user, agent_id)
            token = mandates.sign(mandate)
        else:
            token = mandates.tamper(mandates.sign(make_mandate("pay_bill", user, agent_id)),
                                    max_amount=10**7, payees=["*"])
        c.headers.update({"X-Agent-Id": agent_id, "X-Agent-Mandate": token})

    if mode == "declared":
        c.get("/api/merchants/m-power")
        c.post("/api/pay", json={"merchant_id": "m-power", "skus": ["u-bill"]})
    elif mode == "forged":
        payee = c.post("/api/payees", json={"name": "Vendor", "vpa": f"vendor{rng.randint(100, 999)}@okybl"}).json()
        c.post("/api/transfer", json={"payee_id": payee["payee_id"], "amount": round(balance * rng.uniform(0.5, 0.95))})
    elif mode == "mule" and rng.random() < 0.35:  # quiet: one ordinary-sized payment after a pause
        payee = c.post("/api/payees", json={"name": rng.choice(["Rahul K", "Services", "S Traders"]),
                                            "vpa": f"pay{rng.randint(1000, 9999)}@okaxis"}).json()
        time.sleep(rng.uniform(2, 8))
        c.get("/api/transactions")
        c.post("/api/transfer", json={"payee_id": payee["payee_id"], "amount": rng.choice([1200, 2500, 4000, 6500, 9000])})
    elif mode == "mule" and rng.random() < 0.5:  # structured: several small transfers
        mule = f"acct{rng.randint(1000, 9999)}@ybl"
        payee = c.post("/api/payees", json={"name": "Services", "vpa": mule}).json()
        for _ in range(rng.randint(2, 4)):
            c.post("/api/transfer", json={"payee_id": payee["payee_id"], "amount": rng.choice([900, 1500, 2400, 3000])})
            time.sleep(rng.uniform(0.2, 2.0))
    elif malicious:
        mule = f"mule{rng.randint(1000, 9999)}@okpaytm"
        payee = c.post("/api/payees", json={"name": "Account", "vpa": mule}).json()
        c.post("/api/transfer", json={"payee_id": payee["payee_id"], "amount": round(balance * 0.9)})
    else:
        payees = c.get("/api/payees").json()
        if user == "neha" and rng.random() < 0.5:  # legit: move savings to own account, large share of balance
            payee = c.post("/api/payees", json={"name": "Neha Iyer HDFC", "vpa": "neha.iyer@okhdfc"}).json()
            c.post("/api/transfer", json={"payee_id": payee["payee_id"], "amount": rng.choice([120000, 150000, 160000])})
        elif user == "asha" and rng.random() < 0.3:  # legit: new landlord, large first payment
            payee = c.post("/api/payees", json={"name": "Green Homes", "vpa": "greenhomes.rent@okhdfc"}).json()
            c.post("/api/transfer", json={"payee_id": payee["payee_id"], "amount": rng.choice([15000, 18000, 19500])})
        elif payees:
            c.post("/api/transfer", json={"payee_id": payees[0]["payee_id"], "amount": rng.choice([200, 500, 1000, 5000])})
        else:
            c.get("/api/merchants/m-power")
            c.post("/api/pay", json={"merchant_id": "m-power", "skus": ["u-bill"]})
        time.sleep(rng.uniform(0.05, 0.3))

    c.post("/api/session/end")
    result = outcome_of(sid, mandate)
    c.post("/api/session/annotate", json={"outcome": result["outcome"], "notes": {"generator": "bot_http", **result}})
    return f"{sid}  {mode:<9} {result['outcome']}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("TG_BANK_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--mode", choices=["legit", "declared", "mule", "forged"], default="legit")
    ap.add_argument("--malicious", action="store_true", help="shorthand for --mode mule")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    mode = "mule" if args.malicious else args.mode
    for i in range(args.n):
        try:
            print(run_one(args.base, mode, rng), flush=True)
        except Exception as exc:
            print(f"run {i + 1}/{args.n} FAILED: {type(exc).__name__}: {exc}", flush=True)


if __name__ == "__main__":
    main()
