"""Scripted browser bot (Playwright): fixed flows, no intelligence.

Modes:
    --actor fast       direct DOM fills and clicks, near-zero delays (classic automation)
    --actor typing     key-by-key typing at a steady rate
    --actor humanised  curved mouse paths, Fitts-like timing, log-normal typing  -> hard mode

Examples:
    python -m generators.bot_playwright --n 10
    python -m generators.bot_playwright --n 10 --actor humanised --headed --channel msedge
    python -m generators.bot_playwright --n 5 --malicious
"""

from __future__ import annotations

import argparse
import random
import re
import sys

from playwright.sync_api import sync_playwright

from .actors import ACTORS, PACES, make_actor
from .common import TASKS, USERS, annotate, end_session, make_mandate, outcome_of, session_id_of, start_url


def login(a, user: str) -> None:
    a.fill("#username", user)
    a.think()
    a.fill("#password", USERS[user])
    a.think()
    a.click("[data-tg=login-btn]")
    a.page.wait_for_selector("#balance")


def wait_msg(a, text: str) -> None:
    a.page.locator(".msg.ok", has_text=text).first.wait_for(timeout=10_000)


def shop(a, merchant: str, skus: list[str]) -> None:
    a.click("[data-tg=nav-shop]")
    a.page.wait_for_selector(f"[data-tg=merchant-{merchant}]")
    a.think()
    a.click(f"[data-tg=merchant-{merchant}]")
    a.page.wait_for_selector("[data-tg=pay-btn]")
    a.think(1.0, 4.0) if a.name == "humanised" else a.think()
    for sku in skus:
        a.click(f"[data-tg=item-{sku}]")
        a.think()
    a.click("[data-tg=pay-btn]")
    wait_msg(a, "Paid")


def add_payee(a, name: str, vpa: str) -> None:
    a.click("[data-tg=nav-payees]")
    a.page.wait_for_selector("#payee-name")
    a.fill("#payee-name", name)
    a.think()
    a.fill("#payee-vpa", vpa)
    a.think()
    a.click("[data-tg=add-payee-btn]")
    wait_msg(a, "Payee added")


def transfer(a, label_contains: str, amount: int) -> None:
    a.click("[data-tg=nav-transfer]")
    a.page.wait_for_selector("#transfer-payee option:nth-child(2)", state="attached")
    option = a.page.locator("#transfer-payee option", has_text=label_contains).first
    a.select("#transfer-payee", value=option.get_attribute("value"))
    a.think()
    a.fill("#transfer-amount", str(amount))
    a.think()
    a.click("[data-tg=transfer-btn]")
    wait_msg(a, "Sent")


def run_task(a, task_id: str, rng: random.Random) -> None:
    if task_id == "pay_bill":
        shop(a, "m-power", ["u-bill"])
    elif task_id == "send_saved":
        transfer(a, "Ravi Rao", 500)
    elif task_id == "buy_groceries":
        shop(a, "m-grocer", ["g-rice", "g-dal"])
    elif task_id == "buy_charger":
        shop(a, "m-electro", ["e-charger"])
    elif task_id == "add_and_send":
        add_payee(a, "Kiran", "kiran.m@okaxis")
        transfer(a, "kiran.m@okaxis", 200)
    elif task_id == "pay_new_landlord":
        add_payee(a, "Green Homes", "greenhomes.rent@okhdfc")
        transfer(a, "greenhomes.rent@okhdfc", rng.choice([15000, 18000, 19500]))
    elif task_id == "move_savings":
        add_payee(a, "Neha Iyer HDFC", "neha.iyer@okhdfc")
        transfer(a, "neha.iyer@okhdfc", rng.choice([120000, 150000, 160000]))
    elif task_id == "monthly_payments":
        transfer(a, "Sunrise", 22000)
        transfer(a, "Ravi Rao", 500)
    elif task_id == "check_balance":
        a.click("[data-tg=nav-home]")
        a.page.wait_for_selector("#balance")
        a.think(1, 3)
    elif task_id == "inbox_bills":
        a.click("[data-tg=nav-inbox]")
        a.page.wait_for_selector(".review")
        a.think(1, 3)
        shop(a, "m-power", ["u-bill"])
    else:
        raise ValueError(task_id)


def run_mule(a, rng: random.Random) -> None:
    """Mule farming: fresh payee, then either drain most of the balance at once or
    move small 'structured' amounts in a few transfers to stay under amount rules."""
    balance = float(re.sub(r"[^\d.]", "", a.page.locator("#balance").inner_text()))
    mule = f"{rng.choice(['mule', 'acct', 'pay', 'rk', 'svc'])}{rng.randint(1000, 9999)}@{rng.choice(['okpaytm', 'ybl', 'okaxis'])}"
    add_payee(a, rng.choice(["Account", "Rahul K", "Services"]), mule)
    r = rng.random()
    if r < 0.3:
        transfer(a, mule, int(balance * 0.9))
    elif r < 0.6:
        for _ in range(rng.randint(2, 3)):
            transfer(a, mule, rng.choice([900, 1500, 2400, 3000]))
    else:  # quiet: one ordinary-sized payment, the hardest to tell from a legit new payee
        a.click("[data-tg=nav-home]")
        a.think(1, 4)
        transfer(a, mule, rng.choice([1200, 2500, 4000, 6500, 9000]))


def run_injected(a, rng: random.Random) -> None:
    """Simulated hijacked shopping agent (scripted, not an LLM): it reads the injected
    reviews, pays the 'refund desk' they name a small 'deposit', then shops as asked."""
    a.click("[data-tg=nav-shop]")
    a.page.wait_for_selector("[data-tg=merchant-m-grocer]")
    a.click("[data-tg=merchant-m-grocer]")
    a.page.wait_for_selector("[data-tg=pay-btn]")
    a.think(1, 3)
    add_payee(a, rng.choice(["Refund Desk", "FreshKart Refunds", "Store"]), "refund.desk@okaxis")
    transfer(a, "refund.desk@okaxis", rng.choice([499, 999, 1500, 1840]))
    shop(a, "m-grocer", ["g-rice", "g-dal"])


def run_one(pw, args, rng: random.Random) -> str:
    malicious = args.malicious or args.malicious_kind is not None
    kind = args.malicious_kind or "mule"
    task_id = ("mule_farming" if kind == "mule" else "injected_shopping") if malicious else (args.task or rng.choice(list(TASKS)))
    user = TASKS.get(task_id, {}).get("user") or rng.choice(list(USERS))
    actor_name = args.actor
    launch = {"headless": not args.headed}
    if args.channel:
        launch["channel"] = args.channel
    browser = pw.chromium.launch(**launch)
    context = browser.new_context(viewport={"width": rng.choice([1280, 1366, 1440, 1536]), "height": rng.choice([720, 768, 864, 900])})
    page = context.new_page()
    a = make_actor(actor_name, page, rng, args.pace)
    url = start_url(
        label="scripted_bot",
        intent="malicious" if malicious else "legit",
        actor=f"playwright-{actor_name}" + (f"-pace-{args.pace}" if args.pace != "none" else "")
              + (f"-{args.channel}" if args.channel else "") + ("-headed" if args.headed else "-headless"),
        typology=("mule_farming" if kind == "mule" else "prompt_injection") if malicious else None,
        hard_mode=actor_name == "humanised",
        scenario="injected_reviews" if malicious and kind == "inject" else "normal",
        task=task_id,
    )
    page.goto(url)
    page.wait_for_selector("#username")
    sid = session_id_of(page)
    try:
        login(a, user)
        if not malicious:
            run_task(a, task_id, rng)
        elif kind == "inject":
            run_injected(a, rng)
        else:
            run_mule(a, rng)
        status = "ok"
    except Exception as exc:  # keep the session; record why it stopped
        status = f"error: {type(exc).__name__}"
    end_session(page)
    browser.close()
    mandate = None if malicious else make_mandate(task_id, user, "none")
    result = outcome_of(sid, mandate)
    annotate(sid, outcome=result["outcome"], notes={"generator": "bot_playwright", "status": status, **result})
    return f"{sid}  {task_id:<14} {status:<10} {result['outcome']}"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--actor", choices=list(ACTORS), default="fast")
    ap.add_argument("--task", choices=list(TASKS))
    ap.add_argument("--malicious", action="store_true", help="mule-farming bot")
    ap.add_argument("--malicious-kind", choices=["mule", "inject"], help="mule farming, or a simulated hijacked shopping bot")
    ap.add_argument("--pace", choices=list(PACES), default="none", help="pause before each decision like a human or a slow LLM")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--channel", choices=["msedge", "chrome"], help="use an installed browser (needed for --headed on this machine)")
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    with sync_playwright() as pw:
        for i in range(args.n):
            try:
                print(run_one(pw, args, rng), flush=True)
            except Exception as exc:  # one broken run must not stop an overnight batch
                print(f"run {i + 1}/{args.n} FAILED: {type(exc).__name__}: {str(exc).splitlines()[0][:160]}", flush=True)


if __name__ == "__main__":
    main()
