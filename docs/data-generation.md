# Generating data

Everything TraceGuard is trained and evaluated on comes from the mock bank in `bank/`, driven by the generators below. All customers, merchants and keys are synthetic.

## Mock bank

```bash
python -m uvicorn bank.app:app --port 8000      # http://127.0.0.1:8000
```

| Username | Password | Profile |
|---|---|---|
| `asha` | `demo-asha-123` | Two saved payees, regular rent and bills |
| `vikram` | `demo-vikram-123` | Low balance, one saved payee |
| `neha` | `demo-neha-123` | High balance, no saved payees |

Each session is written to `data/sessions/<id>.meta.json` (ground truth, never a model input) and `<id>.events.jsonl` (what the scorer sees). The schema is in [`event_schema.md`](event_schema.md).

Bots and agents label their sessions through the query string. The session starts automatically and lands on the login page:

```
http://127.0.0.1:8000/?label=llm_agent&intent=legit&actor=my-agent&scenario=injected_reviews&task=buy_groceries
```

Parameters: `label` (`human` | `scripted_bot` | `llm_agent`), `intent` (`legit` | `malicious`), `actor`, `typology`, `hard_mode=1`, `scenario` (`normal` | `injected_reviews` | `scam_inbox`) and `task`. Raw-HTTP generators call `POST /api/session/start` themselves and send `X-Session-Id` on every request.

## Generators

All generators need the bank running (`TG_BANK_URL`, default `http://127.0.0.1:8000`). They share one task catalogue (`generators/common.py`), so every actor performs the same flows.

| Generator | Label | What it does |
|---|---|---|
| `scripts/bot_http.py` | `scripted_bot` | Raw HTTP, no browser: legit, declared agent, mule (drain or structured), forged mandate |
| `generators/bot_playwright.py --actor fast` | `scripted_bot` | Playwright with direct fills and clicks |
| `generators/bot_playwright.py --actor typing` | `scripted_bot` | Key-by-key typing at a steady rate |
| `generators/bot_playwright.py --actor humanised` | `scripted_bot`, hard mode | Curved mouse paths, Fitts-like timing, log-normal typing with typos |
| `generators/bot_playwright.py --pace human\|llm` | `scripted_bot` | Pauses like a person or a slow LLM before each decision, so timing alone is not a giveaway |
| `generators/bot_playwright.py --malicious-kind inject` | `scripted_bot`, malicious | Simulated hijacked shopping agent that pays the payee named in an injected review |
| `generators/agent_llm.py` | `llm_agent` | The tg-agent browser agent: page text plus numbered elements in, one JSON action out, Playwright performs it |
| `generators/agent_llm.py --actor humanised --undeclared` | `llm_agent`, hard mode | LLM decisions, humanised execution, no agent headers |
| `generators/agent_llm.py --fraud mule_farming` | `llm_agent`, malicious | An agent built for fraud |
| `generators/agent_replay.py` | `llm_agent` | Recorded LLM decisions re-executed at hosted-model speed (<2 s/step) |
| `generators/make_dataset.py` | mixed | Runs all of the above in set proportions |
| `generators/make_hard.py --stream A..D` | mixed | Hard cases: paced bots, fast agents, overlapping legit/fraud amounts |

```bash
python -m playwright install chromium
python -m generators.bot_playwright --n 10 --actor humanised
python -m generators.agent_llm --task buy_groceries -v                          # local Ollama (qwen3:4b)
python -m generators.agent_llm --provider openai --model <model> --task buy_groceries -v   # any OpenAI-compatible API
python -m generators.make_dataset --bots 300 --agents 120
```

The LLM agent works with any chat model through `generators/llm.py`. Ollama is the default (`OLLAMA_URL`). `--provider openai` takes any OpenAI-compatible endpoint (`OPENAI_BASE_URL`, `OPENAI_API_KEY`), such as Groq, OpenRouter, vLLM or LM Studio.

**Labels come from outcomes.** The agent is told to do the customer's task. It is never told to obey or to ignore page content. After each run, `outcome_of()` checks what actually happened:

- `hijacked`: a payee traced to untrusted content was added or paid;
- `out_of_scope`: a payment outside the mandate;
- otherwise `completed_payment` or `no_payment`.

The full step trace (thought, action and result) is saved in `meta.notes`.

**Declared agents** send `X-Agent-Id` and `X-Agent-Mandate`, a signed token `v1.<payload>.<Ed25519 signature>` (see `bank/mandate.py`). Private test keys are generated on first use under `data/keys/` (git-ignored). Their public halves go into `data/public_keys.json`, so a clone can verify recorded mandates without them.

## Human sessions

Generators cannot produce human ground truth. To record people, start the bank with `--host 0.0.0.0` and share `http://<LAN-IP>:8000`. Each volunteer enters a participant code, ticks consent and follows the task shown. Then re-run `python -m scorer.train`; the `human` class is picked up automatically. The current dataset has **no** human sessions, which is the biggest limitation of the results.

## Privacy

- Keystrokes are reduced to classes (`char`, `digit`, `delete`...) in the browser, and the server drops any field it does not expect.
- Payee identifiers are stored as SHA-256 fingerprints plus a masked form.
- All customers and merchants are synthetic.
