import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SAMPLES = ROOT / "samples"

# Bundled recorded sessions (see samples/README.md).
HIJACKED = "s-a1af695d7c9f"   # shopping bot pays the VPA planted in a merchant review
FORGED = "s-8060a9e9bab9"     # declared agent with a mandate edited after signing
MULE = "s-c0265fdb9e57"       # fresh payee, balance drained
LEGIT_HTTP = "s-c08710564f9e"
LEGIT_DECLARED = "s-768066b9f9df"
LEGIT_LLM = "s-05024913c98d"  # qwen3:4b agent completing a bill payment inside its mandate


def load_events(sid: str) -> list[dict]:
    path = SAMPLES / f"{sid}.events.jsonl"
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


@pytest.fixture(scope="session")
def engine():
    from scorer.engine import Engine
    return Engine.load()
