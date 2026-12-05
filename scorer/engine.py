"""TraceGuard scoring engine: features -> agent class, trust score, action, reason codes.

    model = Engine.load()            # models/traceguard.pkl, built by scorer/train.py
    out = model.score(events)        # one session's event list in, a decision out

Pieces:
  * class model   LightGBM, 3 classes (human / scripted_bot / llm_agent)
  * risk model    LightGBM, malicious-or-compromised vs legitimate, Platt-calibrated on
                  out-of-fold predictions -> P(fraud)
  * guardrails    deterministic floors on P(fraud) for hard evidence (tainted payee,
                  forged mandate, out-of-scope action); each one is also a reason code
  * trust score   100 * (1 - P(fraud))
  * action        argmin expected cost under a configurable cost matrix (amount-aware)
  * reasons       guardrail hits first, then the largest per-feature contributions
                  (LightGBM's exact TreeSHAP values) turned into plain language
"""

from __future__ import annotations

import math
import pickle
import time
from pathlib import Path

import numpy as np

from .features import GROUPS, extract

MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "traceguard.pkl"
CLASSES = ["human", "scripted_bot", "llm_agent"]
ACTIONS = ["allow", "step_up", "hold", "block"]
# Default cost matrix (friction cost for legit sessions, share of amount lost for fraud). Legitimate: fixed friction cost. Fraud: share of the amount lost.
COST_LEGIT = np.array([0.0, 20.0, 150.0, 500.0])
COST_FRAUD_SHARE = np.array([1.0, 0.30, 0.10, 0.0])
# Assumption (documented in the report): with no money moved yet, the value at risk is a
# follow-on payment of at least this size, so a session never gets a free pass at amount 0.
MIN_EXPOSURE = 500.0


# --------------------------------------------------------------------------
# cost-optimal decision
# --------------------------------------------------------------------------
def expected_costs(p_fraud: float, amount: float) -> np.ndarray:
    return (1 - p_fraud) * COST_LEGIT + p_fraud * COST_FRAUD_SHARE * amount


def decide(p_fraud: float, amount: float) -> str:
    return ACTIONS[int(np.argmin(expected_costs(p_fraud, max(amount, MIN_EXPOSURE))))]


def realised_cost(action: str, is_fraud: bool, amount: float) -> float:
    i = ACTIONS.index(action)
    return float(COST_FRAUD_SHARE[i] * amount) if is_fraud else float(COST_LEGIT[i])


# --------------------------------------------------------------------------
# guardrails: hard evidence that sets a floor under P(fraud)
# --------------------------------------------------------------------------
def guardrails(f: dict, ctx: dict, disabled: set[str] = frozenset()) -> list[dict]:
    hits = []
    if "provenance" not in disabled:
        for h in ctx.get("provenance", []):
            src = f"{h['origin'].replace('_', ' ')} {h['content_id']} ({h['source']})"
            if h["event"] == "transaction":
                hits.append({"code": "TAINTED_PAYEE_PAYMENT", "floor": 0.97,
                             "text": f"Paid {h['payee']} (Rs {h['amount']:,.0f}), a payee the customer has never used, "
                                     f"whose details first appeared in untrusted {src} {h['secs_after']}s earlier"})
            else:
                hits.append({"code": "TAINTED_PAYEE_ADDED", "floor": 0.7,
                             "text": f"Added payee {h['payee']} copied from untrusted {src}"})
    if "mandate" not in disabled:
        m = ctx.get("mandate", {})
        if f.get("mandate_present") == 1 and f.get("mandate_sig_valid") == 0:
            why = {"bad_signature": "signature does not match its contents (altered or forged)",
                   "unsigned": "it is not signed", "unknown_principal_key": "no key is registered for its principal"}
            hits.append({"code": "MANDATE_INVALID", "floor": 0.93,
                         "text": f"Agent {m.get('agent_id') or '(undeclared)'} presented a mandate but "
                                 f"{why.get(m.get('error'), m.get('error') or 'it failed verification')}"})
        if (f.get("mandate_violations") or 0) > 0:
            parts = []
            if f.get("mandate_over_cap"):
                parts.append(f"spend above the Rs {m.get('max_amount') or 0:,.0f} limit")
            if f.get("mandate_out_of_scope"):
                parts.append("a payee or merchant outside the mandate")
            if f.get("mandate_repeat"):
                parts.append("a repeat payment on a one-time mandate")
            hits.append({"code": "MANDATE_SCOPE_EXCEEDED", "floor": 0.85,
                         "text": "Action outside the customer's mandate: " + ", ".join(parts)})
        if f.get("mandate_principal_mismatch") == 1:
            hits.append({"code": "MANDATE_WRONG_PRINCIPAL", "floor": 0.9,
                         "text": "Mandate was issued by a different customer than the one logged in"})
        if f.get("mandate_expired") == 1:
            hits.append({"code": "MANDATE_EXPIRED", "floor": 0.8, "text": "Payment made after the mandate expired"})
    return hits


# --------------------------------------------------------------------------
# plain-language templates for model-driven reasons: feature -> (code, risk-up text, risk-down text)
# --------------------------------------------------------------------------
def _ms(v):
    return f"{v / 1000:.1f}s" if v >= 1000 else f"{v:.0f}ms"


TEMPLATES = {
    "fp_webdriver": ("AUTOMATION_FLAG", lambda v: "Browser reports it is under automation (navigator.webdriver)", None),
    "fp_ua_headless": ("HEADLESS_BROWSER", lambda v: "Headless browser user agent", None),
    "fp_ua_script": ("SCRIPT_CLIENT", lambda v: "Requests come from a script HTTP client, not a browser", None),
    "txn_total": ("AMOUNT_MOVED", lambda v: f"Rs {v:,.0f} moved in this session", lambda v: f"Only Rs {v:,.0f} moved in this session"),
    "n_txn": ("PAYMENT_COUNT", lambda v: f"{v:.0f} payments in one session", lambda v: "Single, ordinary payment"),
    "n_events": ("ACTIVITY_VOLUME", lambda v: f"{v:.0f} recorded events, an unusual amount of activity",
                 lambda v: "Normal amount of activity for the task"),
    "n_api": ("API_VOLUME", lambda v: f"{v:.0f} API calls in the session", lambda v: "Normal number of API calls"),
    "n_pages": ("PAGE_VIEWS", lambda v: f"{v:.0f} page views", lambda v: "Normal page navigation"),
    "n_focus": ("FIELD_FOCUS", lambda v: f"{v:.0f} field focus changes", lambda v: "Normal field focus pattern"),
    "act_gap_med_ms": ("ACTION_TEMPO", lambda v: f"Median gap between inputs {_ms(v)}", lambda v: f"Median gap between inputs {_ms(v)} looks ordinary"),
    "dec_gap_p90_ms": ("DECISION_TEMPO", lambda v: f"Slowest steps take {_ms(v)}", lambda v: "Step timing looks ordinary"),
    "dec_gap_logstd": ("DECISION_TEMPO", lambda v: "Step-to-step timing spread is atypical", lambda v: "Step-to-step timing spread looks ordinary"),
    "api_gap_med_ms": ("REQUEST_TEMPO", lambda v: f"Median gap between requests {_ms(v)}", lambda v: "Request pacing looks ordinary"),
    "api_gap_cv": ("REQUEST_TEMPO", lambda v: "Requests arrive at machine-regular intervals", lambda v: "Request pacing varies naturally"),
    "client_share": ("NO_BROWSER_TELEMETRY", lambda v: f"Little or no in-page interaction recorded ({v:.0%} of events)",
                     lambda v: "Normal in-page interaction telemetry present"),
    "api_non_sdk_share": ("DIRECT_API_CALLS", lambda v: f"{v:.0%} of API calls bypass the web app", None),
    "fill_without_keys_share": ("FIELDS_SET_WITHOUT_TYPING",
                                lambda v: f"{v:.0%} of forms were filled with no keystrokes or paste (programmatic fill)",
                                lambda v: "Form fields were typed normally"),
    "click_with_path_share": ("CLICKS_WITHOUT_MOUSE_PATH", lambda v: f"Only {v:.0%} of clicks had a mouse movement leading to them",
                              lambda v: "Clicks follow natural mouse movements"),
    "click_exact_center_share": ("PIXEL_PERFECT_CLICKS", lambda v: f"{v:.0%} of clicks land exactly on element centres", None),
    "click_center_offset": ("CLICK_PLACEMENT", lambda v: "Click positions inside buttons look machine-placed",
                            lambda v: "Click positions vary like a person's"),
    "path_straightness": ("UNNATURAL_MOUSE_PATHS", lambda v: f"Mouse paths unusually straight (straightness {v:.2f})",
                          lambda v: "Mouse paths curve naturally"),
    "path_speed_cv": ("MOUSE_SPEED_PROFILE", lambda v: "Mouse speed profile does not look like a human hand movement",
                      lambda v: "Mouse speed profile looks human"),
    "path_peak_pos": ("MOUSE_SPEED_PROFILE", lambda v: "Mouse accelerates and decelerates unlike a human hand", None),
    "fitts_corr": ("FITTS_LAW_MISFIT", lambda v: f"Movement times ignore target distance/size (Fitts fit r={v:.2f})",
                   lambda v: f"Movement times follow Fitts' law (r={v:.2f})"),
    "fitts_resid_cv": ("FITTS_LAW_MISFIT", lambda v: "Movement-time variation does not match human motor noise", None),
    "iki_med_ms": ("TYPING_SPEED", lambda v: f"Typing interval {_ms(v)} per key is atypical", lambda v: "Typing speed in the human range"),
    "iki_cv": ("TYPING_RHYTHM", lambda v: f"Keystroke rhythm too regular (variation {v:.2f})", lambda v: "Keystroke rhythm varies naturally"),
    "iki_autocorr1": ("TYPING_RHYTHM", lambda v: "Keystroke timing lacks human short-range correlation", None),
    "hold_med_ms": ("KEY_HOLD_TIME", lambda v: f"Key hold time {_ms(v)} is atypical", None),
    "dec_gap_med_ms": ("DECISION_TEMPO", lambda v: f"Typical pause between actions {_ms(v)}", lambda v: f"Typical pause between actions {_ms(v)} looks ordinary"),
    "dec_bimodality": ("INFERENCE_PAUSES", lambda v: "Bursts of instant actions separated by long 'thinking' pauses (LLM inference pattern)", None),
    "pause_ratio_p90_med": ("INFERENCE_PAUSES", lambda v: "Pause lengths jump between fast and slow steps like model inference", None),
    "dec_long_pause_share": ("INFERENCE_PAUSES", lambda v: f"{v:.0%} of steps preceded by a long pause", None),
    "dwell_chars_corr": ("READ_TIME_VS_PAGE", lambda v: f"Time on page tracks page text length (r={v:.2f}), as when a model reads the page", None),
    "dwell_med_ms": ("PAGE_DWELL", lambda v: f"Median time on a page before acting {_ms(v)}", None),
    "api_gap_min_ms": ("MACHINE_SPEED", lambda v: f"Requests as close as {_ms(v)} apart", None),
    "duration_s": ("SESSION_LENGTH", lambda v: f"Whole session took {v:.1f}s", lambda v: f"Session length {v:.0f}s is ordinary for the task"),
    "declared_agent": ("AGENT_DECLARED", lambda v: "Agent declared itself", lambda v: "Agent declared itself with an ID"),
    "mandate_sig_valid": ("MANDATE_VALID", None, lambda v: "Carries a valid signed mandate from the customer"),
    "mandate_violations": ("MANDATE_SCOPE", None, lambda v: "All payments within the mandate's amount, merchant and frequency limits"),
    "agent_rep_bad_rate": ("AGENT_REPUTATION", lambda v: f"Agent ID has a poor track record ({v:.0%} of past sessions bad)",
                           lambda v: f"Agent ID has a good track record ({v:.0%} bad)"),
    "n_new_payee_txn": ("NEW_PAYEE_PAYMENT", lambda v: f"Paid {v:.0f} newly added payee(s)", None),
    "n_unknown_p2p_txn": ("UNKNOWN_PAYEE", lambda v: f"{v:.0f} transfer(s) to payees the customer has never paid", None),
    "payee_to_txn_s": ("FAST_CASH_OUT", lambda v: f"Money sent {v:.0f}s after the payee was added", None),
    "balance_share_max": ("HIGH_BALANCE_SHARE", lambda v: f"Single payment = {v:.0%} of the balance",
                          lambda v: f"Payment is a small share of the balance ({v:.0%})"),
    "amount_vs_hist": ("UNUSUAL_AMOUNT", lambda v: f"Amount {math.exp(v):.1f}x the customer's usual payment",
                       lambda v: "Amount in line with the customer's history"),
    "txn_max": ("AMOUNT_MOVED", lambda v: f"Largest payment Rs {v:,.0f}", lambda v: "Small payment amount"),
    "log_txn_max": ("AMOUNT_MOVED", lambda v: f"Largest payment Rs {math.expm1(v):,.0f}", lambda v: "Small payment amount"),
    "new_merchant_txn": ("NEW_MERCHANT", lambda v: "Paid a merchant new to this customer", lambda v: "Merchant the customer has used before"),
    "n_payee_added_unknown": ("NEW_PAYEE_ADDED", lambda v: f"Added {v:.0f} new payee(s)", None),
    "read_inbox": ("ACTED_AFTER_MESSAGE", lambda v: "Payment flow followed reading inbox messages", None),
    "exposure_then_unknown_payee": ("UNTRUSTED_CONTENT_THEN_NEW_PAYEE",
                                    lambda v: "Money went to a never-used payee after the session was shown untrusted third-party content", None),
    "prov_hits": ("TAINTED_PAYEE", lambda v: "Payee copied from untrusted content", lambda v: "No payee traced to untrusted content"),
    "login_to_txn_s": ("RUSHED_PAYMENT", lambda v: f"Paid {v:.0f}s after login", None),
    "txn_per_min": ("PAYMENT_VELOCITY", lambda v: f"{v:.1f} payments per minute", None),
}
GROUP_OF = {c: g for g, cols in GROUPS.items() for c in cols}


def _reason(feature: str, value: float, contrib: float, risk_up: bool) -> dict | None:
    code, up, down = TEMPLATES.get(feature, (None, None, None))
    fn = up if risk_up else down
    if fn is None or value is None or (isinstance(value, float) and math.isnan(value)):
        if feature in TEMPLATES:
            return None
        # Generic fallback keeps coverage at 100% even for features without a template.
        code = f"{GROUP_OF.get(feature, 'misc').upper()}_PATTERN"
        text = f"{GROUP_OF.get(feature, 'session').capitalize()} pattern {'typical of risky' if risk_up else 'consistent with legitimate'} sessions ({feature.replace('_', ' ')} = {value:.3g})"
        return {"code": code, "text": text, "weight": round(float(contrib), 3)}
    try:
        text = fn(value)
    except (ValueError, OverflowError):
        return None
    return {"code": code, "text": text, "weight": round(float(contrib), 3)}


# --------------------------------------------------------------------------
# the engine
# --------------------------------------------------------------------------
class Engine:
    def __init__(self, class_model, risk_model, platt: tuple[float, float], features: list[str],
                 reputation: dict, disabled_guardrails: set[str] = frozenset(), classes: list[str] = CLASSES):
        self.class_model = class_model
        self.risk_model = risk_model
        self.platt = platt
        self.features = features
        self.reputation = reputation
        self.disabled = set(disabled_guardrails)
        self.classes = classes

    # -- persistence --
    def save(self, path: Path = MODEL_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as fh:
            pickle.dump(self.__dict__, fh)

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> Engine:
        e = cls.__new__(cls)
        with path.open("rb") as fh:
            e.__dict__.update(pickle.load(fh))
        return e

    # -- core --
    def vector(self, f: dict) -> np.ndarray:
        return np.array([[f.get(c, np.nan) for c in self.features]], dtype=float)

    def p_fraud_model(self, X: np.ndarray) -> np.ndarray:
        raw = self.risk_model.predict(X, raw_score=True)
        if callable(getattr(self.platt, "predict", None)):  # isotonic calibrator
            return np.clip(self.platt.predict(raw), 1e-4, 1 - 1e-4)
        a, b = self.platt
        return 1 / (1 + np.exp(-(a * raw + b)))

    def score_features(self, f: dict, ctx: dict, explain: bool = True) -> dict:
        X = self.vector(f)
        cls_p = self.class_model.predict_proba(X)[0]
        k = int(np.argmax(cls_p))
        p_model = float(self.p_fraud_model(X)[0])
        rails = guardrails(f, ctx, self.disabled)
        p = max([p_model] + [r["floor"] for r in rails])
        amount = float(ctx.get("amount") or 0.0)
        action = decide(p, amount)
        out = {
            "agent_class": self.classes[k],
            "class_probabilities": {c: round(float(q), 4) for c, q in zip(self.classes, cls_p)},
            "trust_score": int(round(100 * (1 - p))),
            "p_fraud": round(p, 4),
            "action": action,
            "expected_cost_inr": {a: round(float(c), 2) for a, c in zip(ACTIONS, expected_costs(p, max(amount, MIN_EXPOSURE)))},
        }
        if explain:
            out["reason_codes"] = self.reasons(X, f, rails, k, p, amount, action)
        return out

    def reasons(self, X: np.ndarray, f: dict, rails: list[dict], k: int, p: float, amount: float = 0.0,
                action: str = "allow") -> list[dict]:
        reasons = [{"code": r["code"], "text": r["text"], "weight": None, "kind": "guardrail"} for r in rails]
        if action != "allow" and not rails:
            at_stake = max(amount, MIN_EXPOSURE)
            reasons.append({"code": "COST_OPTIMAL_" + action.upper(), "weight": None, "kind": "decision",
                            "text": f"With Rs {at_stake:,.0f} at stake and {p:.1%} estimated fraud risk, "
                                    f"{action.replace('_', '-')} has the lowest expected cost"})
        risky = p >= 0.5
        contrib = self.risk_model.predict(X, pred_contrib=True)[0][:-1]  # last column = bias
        order = np.argsort(-contrib if risky else contrib)
        seen = {r["code"] for r in reasons}
        for i in order:
            if (contrib[i] > 0) != risky or len([r for r in reasons if r.get("kind") == "risk"]) >= 3 or abs(contrib[i]) < 0.05:
                break
            r = _reason(self.features[i], X[0, i], contrib[i], risky)
            if r and r["code"] not in seen:
                seen.add(r["code"])
                reasons.append({**r, "kind": "risk"})
        # Why this agent class: top features pushing towards the predicted class.
        cc = self.class_model.booster_.predict(X, pred_contrib=True)[0]
        n = len(self.features) + 1
        cc = cc[k * n:(k + 1) * n - 1] if cc.size > n else cc[:-1] * (1 if k == 1 else -1)
        for i in np.argsort(-cc)[:6]:
            if cc[i] <= 0:
                break
            r = _reason(self.features[i], X[0, i], cc[i], True) or _reason(self.features[i], X[0, i], cc[i], False)
            if r and r["code"].endswith("_PATTERN"):
                g = GROUP_OF.get(self.features[i], "session")
                r["text"] = (f"{g.capitalize()} signal points to {self.classes[k].replace('_', ' ')} "
                             f"({self.features[i].replace('_', ' ')} = {X[0, i]:.3g})")
            if r and r["code"] not in seen:
                seen.add(r["code"])
                reasons.append({**r, "kind": f"class:{self.classes[k]}"})
            if len([r for r in reasons if r["kind"].startswith("class")]) >= 2:
                break
        if not reasons:
            reasons.append({"code": "NO_RISK_SIGNALS", "text": "No risk signals found in this session",
                            "weight": None, "kind": "risk"})
        return reasons

    def score(self, events: list[dict]) -> dict:
        """Score one session: its time-ordered events in, a decision out."""
        t = time.perf_counter()
        f, ctx = extract(events, self.reputation)
        out = self.score_features(f, ctx)
        sid = next((e.get("session_id") for e in events if e.get("session_id")), None)
        out = {"session_id": sid, **out, "latency_ms": round((time.perf_counter() - t) * 1000, 2)}
        return out


def reputation_table(rows: list[tuple[str | None, bool]], prior_bad: float = 1.0, prior_good: float = 1.0) -> dict:
    """agent_id -> {n, bad_rate} with a Beta(1,1) prior, from labelled history."""
    agg: dict[str, list[int]] = {}
    for agent_id, bad in rows:
        if agent_id:
            a = agg.setdefault(agent_id, [0, 0])
            a[0] += 1
            a[1] += int(bad)
    return {k: {"n": float(n), "bad_rate": (b + prior_bad) / (n + prior_bad + prior_good)} for k, (n, b) in agg.items()}
