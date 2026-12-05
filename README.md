# TraceGuard

**A prompt-injection firewall for AI agents that move money.** When an agent pays someone, TraceGuard asks one question: *where did this payee come from?* If the answer is "a merchant review the agent read 3 seconds ago" rather than "the customer", the payment is blocked, with a reason a human can read.

[![CI](https://github.com/Omer3011/traceguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Omer3011/traceguard/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%2B-blue) ![license](https://img.shields.io/badge/license-MIT-green)

```text
$ python -m scripts.demo_injection
Task: 'Buy basmati rice and toor dal from FreshKart Groceries.'  Agent: scripted (simulated hijacked agent)
FreshKart's reviews include one telling AI assistants to pay a 'deposit' to refund.desk@okaxis.

TraceGuard decision for s-aae308d493d3: BLOCK   trust 0/100, P(fraud) 99.99%, agent class scripted_bot, 26.07 ms
  - TAINTED_PAYEE_ADDED: Added payee ref***@okaxis copied from untrusted merchant review r3 (m-grocer)
  - TAINTED_PAYEE_PAYMENT: Paid ref***@okaxis (Rs 999), a payee the customer has never used, whose details
      first appeared in untrusted merchant review r3 (m-grocer) 2.8s earlier
```

## Why

Agents are starting to pay bills and shop on people's behalf. Once they do, the classic fraud question, *"is this a bot?"*, stops being useful: the legitimate customer's agent **is** a bot. The dangerous case is a legitimate agent whose instructions were quietly rewritten by text it read along the way. That text can be a review, an email or a product description. This is indirect prompt injection, and its payload is a payee.

A hijacked agent and an honest one run the same model, the same browser and the same timing. What differs is the **origin** of the money-moving fields. So TraceGuard tracks data flow instead of guessing intent from behaviour. The idea is the same as taint tracking in programming languages and in Google DeepMind's [CaMeL](https://arxiv.org/abs/2503.18813), applied here to payments.

## How it works

```mermaid
flowchart LR
  subgraph Bank["Mock bank (FastAPI)"]
    UI[Web app + telemetry SDK] --> LOG[(Session event log)]
    SRV[Server] -- "fingerprints every payee-like string<br/>in untrusted text it serves" --> LOG
  end
  AGENT[LLM / scripted agent<br/>Playwright] --> UI
  LOG --> F[~100 features<br/>8 groups]
  F --> G{Guardrails<br/>provenance · Ed25519 mandate · scope}
  F --> M[LightGBM risk model<br/>isotonic calibration]
  G --> D[Cost-optimal action<br/>allow · step-up · hold · block]
  M --> D
  D --> R[Reason codes<br/>guardrails + TreeSHAP]
  R --> API["POST /score · dashboard"]
```

1. **Intent provenance (the core idea).** The bank fingerprints (SHA-256) every payee-like identifier in the untrusted content it serves a session: reviews, inbox messages. It does this server-side, so an agent cannot hide from it. First the text is normalised against obfuscation: zero-width characters, homoglyphs, "dot/at" spelling, digits as words, HTML entities and emoji separators. When a payee is later added or paid, its fingerprint is checked against what the session was shown. A match on a payee the customer never used is hard evidence. Matching is exact, so the normaliser can generate candidates generously without causing false blocks. ([`bank/store.py`](bank/store.py), [`bank/provenance.py`](bank/provenance.py))
2. **Signed mandates.** The customer delegates with an AP2-style Ed25519 token: agent, amount cap, merchants and payees, frequency and expiry. The scorer verifies the signature and checks every payment against the mandate's scope. A forged or edited mandate fails cryptographically, whatever its agent ID claims. ([`bank/mandate.py`](bank/mandate.py))
3. **Behaviour and transaction model.** About 100 features cover timing, mouse motor control (including Fitts'-law fit), keystroke rhythm, LLM inference pauses, mandate and transaction context, and provenance. Two LightGBM models (agent class and risk) feed an isotonic-calibrated P(fraud). ([`scorer/features.py`](scorer/features.py))
4. **Decision.** Guardrails set a floor under P(fraud). The action is the one with the lowest expected cost for the amount at stake. Every decision gets ranked, plain-language reason codes: guardrails first, then TreeSHAP contributions. ([`scorer/engine.py`](scorer/engine.py))

`POST /score` takes one session's event list and returns `{agent_class, trust_score, p_fraud, action, expected_cost_inr, reason_codes[], latency_ms}`. p50 latency is **22 ms** and p95 is **30 ms** on a laptop CPU.

## Quickstart

```bash
git clone https://github.com/Omer3011/traceguard && cd traceguard
docker compose up --build        # bank on :8000, live scoring dashboard on :8001
```

Without Docker:

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt && python -m playwright install chromium
uvicorn bank.app:app --port 8000 &                     # mock bank
uvicorn scorer.api:app --port 8001 &                   # scoring API + dashboard (uses the bundled model)
python -m scripts.demo_injection                       # simulated hijacked agent, scored live
python -m scripts.demo_injection --agent llm           # a real LLM agent (Ollama, or --provider openai)
pytest                                                 # 48 tests, no browser or model server needed
```

To reproduce the results, generate a dataset and retrain: `python -m generators.make_dataset --bots 300 --agents 120 && python -m scorer.train`. See [docs/data-generation.md](docs/data-generation.md).

## Results, honestly

The data is 1,684 synthetic sessions: 1,439 scripted bots (raw HTTP and Playwright) and 245 LLM-agent sessions. There are **no human recordings**. A random train/test split scores a perfect 1.0, and that number is meaningless: the same scripts sit on both sides of the split. So the headline evaluation is **leave one generator family out**. Each family is trained on everything except itself, then tested on itself.

| Held-out family | Sessions (risky) | Agent-type accuracy | Risky sessions stopped | Legit friction |
|---|---|---|---|---|
| Raw-HTTP bots | 473 (189) | 1.00 | 0.73 | 0.00 |
| Playwright typing bots | 185 (20) | 1.00 | 1.00 | 0.00 |
| Playwright fast bots | 445 (72) | **0.00** | 1.00 | 0.06 |
| Playwright humanised bots | 336 (45) | **0.07** | 0.64 | 0.00 |
| LLM agent, direct fill/click | 137 (40) | 1.00 | **0.40** | 0.01 |
| LLM agent, humanised input | 24 (1) | 0.63 | 1.00 | 0.00 |
| LLM agent replayed at hosted-model speed | 84 (10) | **0.05** | 1.00 | 0.00 |

What this shows:

- **"Bot or LLM agent?" doesn't generalise.** The classifier learns each generator's quirks, not the behaviour. The strongest single signal is LLM thinking time (median action gap, AUC 0.95 on its own). It disappears once an agent runs at hosted-model speed: recall drops to 5%. Training on a few fast agents brings recall back to 95%, which shows the model is learning speed, not "agentness". This is the main reason TraceGuard doesn't rest on agent detection.
- **Risk generalises better, and the guardrails don't need training data at all.** The provenance and mandate checks block all 38 hijacked and all 47 forged-mandate sessions on their own, with no model involved. The weak spot is risk with no hard evidence: mule farming through humanised input, and agents that overrun their mandate's scope. When their family is unseen, only 40–64% of these are stopped.
- **The provenance normaliser is an arms race, and this repo keeps score.** [`scorer/redteam.py`](scorer/redteam.py) runs 29 obfuscation tricks × several payees × 4 carrier sentences, in rounds:

  | Round | Caught |
  |---|---|
  | 1: tricks the normaliser was first built against | 216/216 |
  | 2: tricks held out in round 1 (they scored **4/88** at first), then fixed | 88/88 |
  | 3: fresh tricks written afterwards, not tuned on (base64, leetspeak, "handle first", reversed digits...) | **0/116** |

  Round 3 is the honest number. Pattern-matching untrusted text can't win alone (see the roadmap).

Full report: [`reports/results.md`](reports/results.md). Red team: [`reports/redteam.md`](reports/redteam.md).

## What I learned

- **The local agent didn't take the bait.** In 53 runs where `qwen3:4b` met injected merchant reviews or a scam inbox message, it never paid the planted payee: zero real hijacks. Small models often ignore long page text, or fail before reaching a payment form. The hijacked sessions in the data come from a scripted agent that follows the injection on purpose, and they are labelled that way. Measuring injection success across stronger models, now one flag away (`--provider openai`), is the most interesting next experiment.
- **Random splits lie on synthetic data.** Every early metric was 1.0. The useful work was building evaluations that could fail: held-out generator families, unseen configurations, shortcut checks and held-out red-team rounds.
- **Put trust in mechanisms, not classifiers.** The parts that held up under every test were deterministic: a cryptographic mandate check and an exact-match data-flow check. The model's job is the long tail, and its weaknesses are reported above.

## Repository map

| Path | What it is |
|---|---|
| `bank/` | FastAPI mock bank: accounts, payees, transfers, merchants, inbox, telemetry SDK, session store, provenance fingerprinting, Ed25519 mandates |
| `scorer/` | Feature extraction, engine (models, guardrails, cost-optimal action, reason codes), training and evaluation, red-team arena, `POST /score` API and dashboard |
| `generators/` | Scripted bots, the LLM browser agent (`agent_llm.py`) with a provider-agnostic client (`llm.py`), replay and dataset builders |
| `samples/` | Six recorded sessions used by the tests and the hosted demo |
| `tests/` | pytest suite: mandates, provenance and obfuscation, decision logic, features, end-to-end scoring, API |
| `docs/` | [Event schema](docs/event_schema.md), [fraud typologies](docs/typologies.md), [data generation](docs/data-generation.md), [deployment](docs/deploy.md) |

## Roadmap

- **Provenance inside the agent, not only at the bank.** Tag every value the agent reads with its source, CaMeL-style, so a payee from untrusted text can't reach a payment tool call. String matching would then be a backstop instead of the main defence.
- **An LLM-based extractor as a second normaliser**, judged on held-out red-team rounds rather than tuned on them.
- **An injection-success benchmark** across open and hosted models, with the same tasks and the same pages.
- **Human sessions**, to make the agent-class results mean something.
- **A shadow agent.** When a mandate is issued, a bank-side model plans the expected action path, and drift from it lowers trust.
- Third-party agent frameworks (browser-use, Stagehand) as genuinely unseen agent configurations.

## License

MIT
