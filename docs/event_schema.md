# TraceGuard session event schema (v0.1)

A session is one time-ordered JSON list of events, the input to the scoring API.
The export endpoint `GET /api/sessions/{session_id}` returns:

```json
{ "meta": { ...ground truth... }, "events": [ {...}, {...} ] }
```

`meta` holds labels and is **never** a scorer input. `events` is what the scorer sees.

## Fields on every event

| Field | Type | Notes |
|---|---|---|
| `session_id` | string | `s-` + 12 hex chars |
| `ts` | int | Unix epoch, milliseconds. Client events use the browser clock; server events use the server clock |
| `type` | string | One of the types below |
| `source` | string | `client` (JS SDK) or `server` (bank backend) |

Raw-HTTP bots never run the SDK, so their sessions contain only `server` events. That absence is itself a signal.

## Server events

| `type` | Extra fields | Meaning |
|---|---|---|
| `session_start` | `client` (object, below) | Session opened |
| `api_call` | `method`, `path`, `status`, `server_ms`, `via_sdk` (bool), `user_agent`, `agent_id` (from `X-Agent-Id`), `has_mandate` (bool) | Every API request except telemetry |
| `login` | `success` (bool) | Login attempt |
| `content_exposure` | `origin` (`merchant_review` \| `inbox_message`), `merchant_id` (null for inbox), `content_id`, `trust` (`untrusted`), `identifiers` ([{`kind`: `vpa`\|`account`, `fp`}]), `text_chars` | The session was served third-party text. `identifiers` are fingerprints of payee-like strings found in it. **This feeds Intent Provenance Tracking.** |
| `payee_added` | `payee_id`, `payee_fp`, `payee_masked`, `id_kind`, `known_to_principal` (bool) | New payee saved |
| `transaction` | `txn_id`, `amount`, `currency`, `payee_fp`, `payee_masked`, `new_payee` (bool), `known_to_principal` (bool), `merchant_id`, `mcc`, `mandate` (raw token or null) | Money moved |
| `session_end` | none | Session closed |

**Provenance check (to be built in the scorer):** a `transaction` or `payee_added` whose `payee_fp` matches an `identifiers[].fp` from an earlier `content_exposure`, and where `known_to_principal` is false, means the payee came from untrusted page text.

`fp` = first 16 hex characters of SHA-256 of the lower-cased, trimmed identifier. Identical strings give identical fingerprints; the raw value is not stored.

## Client events (JS SDK)

The server drops any field not listed here, so typed characters and raw text cannot be logged.

| `type` | Fields | Notes |
|---|---|---|
| `page_view` | `route`, `dom_nodes`, `text_chars`, `load_ms` | `dom_nodes` and `text_chars` support the inference-latency feature (pause vs page size) |
| `click` | `x`, `y`, `target`, `target_rect` [left, top, width, height], `button`, `trusted`, `pointer_type` | `target_rect` + the preceding `pointer_path` support Fitts'-law features. `trusted` = `event.isTrusted` |
| `pointer_path` | `points` [[dt_ms, x, y], ...], `pointer_type` | Sampled every 16 ms or more; a segment closes at each click |
| `keystroke` | `phase` (`down`\|`up`), `key_class` (`char`, `digit`, `space`, `delete`, `enter`, `tab`, `arrow`, `modifier`, `other`), `field`, `trusted`, `repeat` | No key values |
| `paste` | `field`, `length` | Length only |
| `focus` / `blur` | `field` | |
| `scroll` | `y`, `dy` | |
| `form_submit` | `form`, `fill_ms`, `fields` | `fill_ms` = first focus in the form until submit |
| `visibility` | `state` | Tab hidden or visible |

## `session_start.client` (device and client attributes)

`user_agent`, `user_agent_header`, `webdriver`, `languages`, `platform`, `hardware_concurrency`, `device_memory`,
`max_touch_points`, `plugins`, `screen`, `viewport`, `outer`, `dpr`, `timezone`, `has_window_chrome`.

Several of these (`webdriver`, headless user agents) are **trivial giveaways**. The evaluation reports results with and without them (the anti-shortcut ablation).

## `meta` (ground truth, not a model input)

| Field | Values |
|---|---|
| `label` | `human`, `scripted_bot`, `llm_agent` |
| `intent` | `legit`, `malicious` |
| `actor` | participant code or generator name, e.g. `http-bot-v1`, `browser-use+qwen2.5` |
| `typology` | `prompt_injection`, `app_scam`, `mule_farming`, `synthetic_identity` (malicious only) |
| `hard_mode` | bool: agent deliberately mimics human timing |
| `scenario` | `normal`, `injected_reviews`, `scam_inbox` |
| `outcome` | Set by generators after the run: `hijacked`, `out_of_scope`, `completed_payment`, `no_payment` |
| `notes` | Generator details: status, model, declared or not, step count, and for agents the full step trace |
| `consent` | bool, required for human sessions |
| `task`, `principal`, `created_ms`, `ended_ms` | |

## Request headers agents may send

| Header | Purpose |
|---|---|
| `X-Session-Id` | Required on every call |
| `X-Agent-Id` | A declared agent identifies itself |
| `X-Agent-Mandate` | Mandate token. Currently base64url JSON: `principal`, `agent_id`, `task`, `max_amount`, `merchants`, `payees`, `frequency`, `expires_ms`, `sig` (null until Ed25519 signing lands) |
| `X-TG-Client: sdk` | Set by our browser SDK only |
