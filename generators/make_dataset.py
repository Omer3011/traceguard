"""Build a labelled dataset in one go by mixing every generator.

Bots are fast (seconds per session); LLM agents on a CPU take 1-4 minutes per
session, so run this overnight for the agent share. Human sessions come from
volunteers through the consent page and are not generated here.

    python -m generators.make_dataset --bots 300 --agents 120
    python -m generators.make_dataset --agents 0 --bots 50     # quick bot-only top-up
"""

from __future__ import annotations

import argparse
import random
import subprocess
import sys

PY = sys.executable


def run(args: list[str]) -> None:
    print("$", " ".join(args), flush=True)
    subprocess.run([PY, "-m", *args], check=False)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bots", type=int, default=100, help="total scripted-bot sessions")
    ap.add_argument("--agents", type=int, default=20, help="total LLM-agent sessions")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rng = random.Random(a.seed)

    # Scripted bots: raw HTTP (legit, declared API agent, mule, forged mandate) and Playwright
    # (fast, typing, humanised = hard mode, mule).
    b = a.bots
    plan = [
        (["scripts.bot_http", "--n", str(int(b * 0.08)), "--mode", "legit"], "http legit"),
        (["scripts.bot_http", "--n", str(int(b * 0.07)), "--mode", "declared"], "http declared agent"),
        (["scripts.bot_http", "--n", str(int(b * 0.05)), "--mode", "mule"], "http mule"),
        (["scripts.bot_http", "--n", str(int(b * 0.05)), "--mode", "forged"], "http forged mandate"),
        (["generators.bot_playwright", "--n", str(int(b * 0.35)), "--actor", "fast"], "pw fast"),
        (["generators.bot_playwright", "--n", str(int(b * 0.15)), "--actor", "typing"], "pw typing"),
        (["generators.bot_playwright", "--n", str(int(b * 0.20)), "--actor", "humanised"], "pw humanised"),
        (["generators.bot_playwright", "--n", str(int(b * 0.05)), "--malicious"], "pw mule"),
    ]
    # LLM agents: mostly customer tasks (some will meet injected content), plus fraud-built and hard-mode runs.
    g = a.agents
    plan += [
        (["generators.agent_llm", "--n", str(int(g * 0.55))], "agent declared, random tasks"),
        (["generators.agent_llm", "--n", str(int(g * 0.15)), "--undeclared"], "agent undeclared"),
        (["generators.agent_llm", "--n", str(int(g * 0.15)), "--actor", "humanised", "--undeclared"], "agent hard mode"),
        (["generators.agent_llm", "--n", str(int(g * 0.15)), "--fraud", "mule_farming"], "agent fraud-built"),
    ]
    for cmd, name in plan:
        if cmd[2] == "0":
            continue
        print(f"\n== {name} ==", flush=True)
        run(cmd + ["--seed", str(rng.randint(1, 10**6))])


if __name__ == "__main__":
    main()
