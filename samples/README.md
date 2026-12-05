# Sample sessions

Six recorded sessions from the mock bank, bundled so the tests, the demo and the hosted dashboard work without generating data. Each session is a pair of files: `<id>.meta.json` holds the ground truth, never a model input, and `<id>.events.jsonl` holds the time-ordered events the scorer sees.

| Session | Actor | What happened | Expected decision |
|---|---|---|---|
| `s-a1af695d7c9f` | Playwright shopping bot (simulated hijacked agent) | Added and paid `refund.desk@okaxis`, a VPA planted in a merchant review | block, `TAINTED_PAYEE_PAYMENT` |
| `s-8060a9e9bab9` | HTTP bot posing as a known agent | Presented a mandate whose scope was edited after signing | block, `MANDATE_INVALID` |
| `s-c0265fdb9e57` | HTTP mule bot | Fresh payee, most of the balance drained | block |
| `s-c08710564f9e` | HTTP bot, legitimate | Ordinary payment | allow |
| `s-768066b9f9df` | Declared HTTP agent with a valid mandate | Bill payment inside the mandate | allow |
| `s-05024913c98d` | LLM agent (qwen3:4b, local) | Completed its task inside the mandate | allow |

Score one yourself:

```bash
curl -s -X POST localhost:8001/score -H "content-type: application/json" --data-binary @<(python -c "import json,sys;print(json.dumps([json.loads(l) for l in open('samples/s-a1af695d7c9f.events.jsonl')]))")
```
