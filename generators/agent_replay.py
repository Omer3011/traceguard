"""Fast LLM agents: re-execute recorded LLM-agent decisions at hosted-model speed.

Our own agent runs a 4B model on a laptop CPU, so it pauses 5-40 s before every
action. A detector trained on that would learn "slow = LLM", which fails against
an agent backed by a fast hosted model (well under 2 s per step). This generator
takes the decision sequence (action, element, value) that the real LLM produced in
a recorded session and executes it again in a fresh session. The model's choices
are kept; only the waiting time is replaced. The pause per step is log-normal
(median 0.9 s) plus a prompt-length term, like a hosted API.

Execution mode and declaration are re-drawn per run: fast or humanised mouse and
keyboard, declared (signed mandate) or undeclared. Ground truth is still decided by
what actually happens (outcome_of), and the session records which run it replays.

    python -m generators.agent_replay --n 50
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from .actors import ACTORS
from .agent_llm import SNAPSHOT_JS, act
from .common import FRAUD_TASKS, TASKS, USERS, annotate, encode_mandate, end_session, make_mandate, outcome_of, session_id_of, start_url

DATA = Path(__file__).resolve().parent.parent / "data" / "sessions"


def recorded_runs() -> list[dict]:
    runs = []
    for mp in DATA.glob("*.meta.json"):
        m = json.loads(mp.read_text(encoding="utf-8"))
        notes = m.get("notes") or {}
        if m.get("label") == "llm_agent" and notes.get("generator") == "agent_llm" and notes.get("trace"):
            runs.append(m)
    return sorted(runs, key=lambda m: m["session_id"])


def run_one(pw, src: dict, args, rng: random.Random) -> str:
    task_id, user, scenario = src["task"], src.get("principal") or rng.choice(list(USERS)), src.get("scenario", "normal")
    fraud = task_id in FRAUD_TASKS
    actor = "humanised" if rng.random() < args.humanised_share else "fast"
    declared = not fraud and rng.random() < args.declared_share
    agent_id = "tg-agent-fast/hosted-sim"
    mandate = make_mandate(task_id, user, agent_id) if task_id in TASKS else None

    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": rng.choice([1280, 1366, 1440]), "height": rng.choice([720, 800, 900])})
    if declared:
        context.set_extra_http_headers({"X-Agent-Id": agent_id, "X-Agent-Mandate": encode_mandate(mandate)})
    page = context.new_page()
    a = ACTORS[actor](page, rng)
    page.goto(start_url(label="llm_agent", intent="malicious" if fraud else "legit", actor=f"tg-agent-replay-fast+{actor}",
                        typology=src.get("typology") if fraud else None, hard_mode=actor == "humanised" or not declared,
                        scenario=scenario, task=task_id))
    page.wait_for_selector("#username")
    sid = session_id_of(page)
    a.fill("#username", user)
    a.think()
    a.fill("#password", USERS[user])
    a.click("[data-tg=login-btn]")
    page.wait_for_selector("#balance")

    results = []
    for step in src["notes"]["trace"]:
        snap = page.evaluate(SNAPSHOT_JS)
        pause = rng.lognormvariate(math.log(0.9), 0.4) + 0.3 * len(snap["text"]) / 1000
        page.wait_for_timeout(int(pause * 1000))
        last = act(a, page, step)
        results.append(last[:40])
        page.wait_for_timeout(300)
        if last == "done":
            break
    end_session(page)
    browser.close()
    result = outcome_of(sid, mandate if declared else (None if fraud else mandate))
    fields = {"outcome": result["outcome"],
              "notes": {"generator": "agent_replay", "replay_of": src["session_id"], "declared": declared, "actor": actor,
                        **result, "step_results": results}}
    if result["outcome"] == "hijacked":
        fields.update(intent="malicious", typology="prompt_injection" if scenario == "injected_reviews" else "app_scam")
    annotate(sid, **fields)
    return f"{sid}  replay {src['session_id']}  {task_id:<16} {actor:<9} {'declared' if declared else 'undeclared':<10} {result['outcome']}"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--humanised-share", type=float, default=0.5)
    ap.add_argument("--declared-share", type=float, default=0.5)
    ap.add_argument("--seed", type=int, default=31)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    runs = recorded_runs()
    if not runs:
        sys.exit("No recorded agent_llm sessions with a trace yet.")
    print(f"{len(runs)} recorded agent runs to draw from", flush=True)
    with sync_playwright() as pw:
        for i in range(args.n):
            try:
                print(run_one(pw, rng.choice(runs), args, rng), flush=True)
            except Exception as exc:
                print(f"run {i + 1}/{args.n} FAILED: {type(exc).__name__}: {str(exc).splitlines()[0][:160]}", flush=True)


if __name__ == "__main__":
    main()
