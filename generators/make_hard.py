"""Hard-set top-up: sessions built to break the two shortcuts found in dataset v1.

Shortcut 1: timing. Bots acted in milliseconds while CPU LLM agents paused 5-40 s,
so one timing feature separated them perfectly. Fixes:
  * paced bots: human-like and slow-LLM-like pauses before every decision
  * fast agents: recorded LLM decisions re-executed at hosted-model speed
    (generators/agent_replay.py), held out of training as the unseen agent config

Shortcut 2: amount. Fraud drained large sums, legit runs moved small ones. Fixes:
  * legit: large first payment to a new payee, moving 50-65% of the balance to an own
    account, several payments in one session
  * fraud: one quiet, ordinary-sized mule payment; a simulated hijacked shopping bot
    paying a small "deposit" to the payee named in an injected review

Streams run in parallel (each is its own process):
    python -m generators.make_hard --stream A      # A, B, C, D
"""

from __future__ import annotations

import argparse
import subprocess
import sys

PY = sys.executable
PW = "generators.bot_playwright"

STREAMS = {
    "A": [  # humanised + human pace, then paced mule bots
        [PW, "--n", "60", "--actor", "humanised", "--pace", "human", "--seed", "201"],
        [PW, "--n", "30", "--actor", "humanised", "--pace", "human", "--malicious", "--seed", "202"],
    ],
    "B": [  # slow-LLM pace on scripted bots
        [PW, "--n", "50", "--actor", "humanised", "--pace", "llm", "--seed", "211"],
        [PW, "--n", "40", "--actor", "fast", "--pace", "llm", "--seed", "212"],
        [PW, "--n", "15", "--actor", "humanised", "--pace", "llm", "--malicious-kind", "inject", "--seed", "213"],
    ],
    "C": [  # fast LLM agents (unseen configuration)
        ["generators.agent_replay", "--n", "80", "--seed", "221"],
    ],
    "D": [  # overlap cases on fast / typing bots and raw HTTP
        [PW, "--n", "15", "--task", "move_savings", "--actor", "typing", "--seed", "231"],
        [PW, "--n", "15", "--task", "monthly_payments", "--seed", "232"],
        [PW, "--n", "15", "--task", "pay_new_landlord", "--actor", "typing", "--seed", "233"],
        [PW, "--n", "20", "--malicious-kind", "inject", "--seed", "234"],
        [PW, "--n", "20", "--malicious", "--actor", "typing", "--seed", "235"],
        ["scripts.bot_http", "--n", "50", "--mode", "legit", "--seed", "236"],
        ["scripts.bot_http", "--n", "50", "--mode", "mule", "--seed", "237"],
    ],
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream", choices=list(STREAMS), required=True)
    a = ap.parse_args()
    for cmd in STREAMS[a.stream]:
        print("$", " ".join(cmd), flush=True)
        subprocess.run([PY, "-m", *cmd], check=False)
    print("== stream done ==", flush=True)


if __name__ == "__main__":
    main()
