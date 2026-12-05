"""Session event log -> engineered feature vector.

Input is exactly what the scoring API receives: one session's time-ordered list
of events (schema in docs/event_schema.md). Output is a flat dict of floats;
NaN means "not observable in this session" (LightGBM handles it natively).

Feature groups (used for ablations, see GROUPS):
    shortcut   trivial client fingerprints (navigator.webdriver, headless/script user agent, ...)
    timing     action rhythm, pauses, the LLM inference-latency fingerprint
    motor      pointer paths, Fitts'-law fit, velocity profile, click offsets
    keys       keystroke rhythm, fills without keystrokes, pastes
    nav        pages, API usage, SDK presence
    mandate    declaration, Ed25519 signature, scope checks, agent reputation
    txn        amounts, new payees, behaviour vs the principal's history
    provenance payees traced back to untrusted content
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bank import mandate as mandates  # noqa: E402
from bank import seed  # noqa: E402
from bank.store import fingerprint  # noqa: E402

NAN = float("nan")
SCRIPT_UA = ("python", "httpx", "requests", "curl", "okhttp", "wget", "go-http", "java/")
ACTION_TYPES = {"click", "form_submit"}


# --------------------------------------------------------------------------
# small numeric helpers (all NaN-safe)
# --------------------------------------------------------------------------
def _arr(x) -> np.ndarray:
    return np.asarray(list(x), dtype=float)


def _med(a) -> float:
    a = _arr(a)
    return float(np.median(a)) if a.size else NAN


def _mean(a) -> float:
    a = _arr(a)
    return float(a.mean()) if a.size else NAN


def _cv(a) -> float:
    a = _arr(a)
    return float(a.std() / a.mean()) if a.size >= 2 and a.mean() > 0 else NAN


def _q(a, q) -> float:
    a = _arr(a)
    return float(np.quantile(a, q)) if a.size else NAN


def _corr(x, y) -> float:
    x, y = _arr(x), _arr(y)
    if x.size < 3 or x.std() == 0 or y.std() == 0:
        return NAN
    return float(np.corrcoef(x, y)[0, 1])


def _autocorr1(a) -> float:
    a = _arr(a)
    if a.size < 4 or a.std() == 0:
        return NAN
    return float(np.corrcoef(a[:-1], a[1:])[0, 1])


def _bimodality(a) -> float:
    """Sarle's bimodality coefficient on log-gaps (>0.555 suggests two modes: act fast / think long)."""
    a = np.log1p(_arr(a))
    n = a.size
    if n < 5 or a.std() == 0:
        return NAN
    m = a - a.mean()
    s = a.std()
    g = (m ** 3).mean() / s ** 3
    k = (m ** 4).mean() / s ** 4 - 3
    return float((g ** 2 + 1) / (k + 3 * (n - 1) ** 2 / ((n - 2) * (n - 3))))


# --------------------------------------------------------------------------
# principal profile (bank-side knowledge, not from the session)
# --------------------------------------------------------------------------
def principal_profile(principal_id: str | None) -> dict | None:
    u = seed.USERS.get(principal_id or "")
    if not u:
        return None
    amounts = [h["amount"] for h in u["history"]]
    return {
        "balance": u["balance"],
        "hist_median": float(np.median(amounts)) if amounts else NAN,
        "hist_max": float(max(amounts)) if amounts else NAN,
        "known_merchants": {h["merchant_id"] for h in u["history"] if h.get("merchant_id")},
    }


# --------------------------------------------------------------------------
# main extractor
# --------------------------------------------------------------------------
def extract(events: list[dict], reputation: dict | None = None) -> tuple[dict, dict]:
    """Return (features, context). `context` carries details for reason codes
    (e.g. which review a payee came from); it is never a model input."""
    ev = sorted(events, key=lambda e: e.get("ts", 0))
    f: dict[str, float] = {}
    ctx: dict = {}
    client = [e for e in ev if e.get("source") == "client"]
    by = lambda t: [e for e in ev if e.get("type") == t]  # noqa: E731
    t0 = ev[0]["ts"] if ev else 0

    # ---- shortcut: trivial client fingerprints -------------------------
    start = next((e for e in ev if e.get("type") == "session_start"), {})
    ci = start.get("client", {}) or {}
    api = by("api_call")
    ua = (ci.get("user_agent") or ci.get("user_agent_header") or (api[0].get("user_agent") if api else "") or "").lower()
    f["fp_webdriver"] = float(bool(ci.get("webdriver")))
    f["fp_ua_headless"] = float("headless" in ua)
    f["fp_ua_script"] = float(any(s in ua for s in SCRIPT_UA))
    f["fp_plugins0"] = float(ci.get("plugins", 1) == 0) if "plugins" in ci else NAN
    vp, outer = ci.get("viewport"), ci.get("outer")
    f["fp_outer_eq_viewport"] = float(vp == outer) if vp and outer else NAN

    # ---- nav: pages, API, SDK presence ---------------------------------
    pages = by("page_view")
    f["n_events"] = len(ev)
    f["client_share"] = len(client) / max(len(ev), 1)
    f["duration_s"] = (ev[-1]["ts"] - t0) / 1000 if ev else 0.0
    f["n_pages"] = len(pages)
    f["n_api"] = len(api)
    f["api_non_sdk_share"] = _mean(0.0 if a.get("via_sdk") else 1.0 for a in api) if api else NAN
    f["api_per_page"] = len(api) / len(pages) if pages else NAN
    f["api_err_share"] = _mean(float(a.get("status", 200) >= 400) for a in api) if api else NAN
    f["n_scroll"] = len(by("scroll")) + len(by("wheel"))
    f["n_focus"] = len(by("focus"))
    f["n_visibility"] = len(by("visibility"))
    api_ts = [a["ts"] for a in api]
    api_gaps = np.diff(api_ts) if len(api_ts) > 1 else []
    f["api_gap_med_ms"] = _med(api_gaps)
    f["api_gap_min_ms"] = float(np.min(api_gaps)) if len(api_gaps) else NAN
    f["api_gap_cv"] = _cv(api_gaps)

    # ---- timing: action rhythm + LLM inference-latency fingerprint -----
    acts = [e for e in client if e["type"] in ACTION_TYPES or (e["type"] == "keystroke" and e.get("phase") == "down")]
    if not acts:  # raw-HTTP clients: their actions are their API calls
        acts = [a for a in api if not a.get("via_sdk")]
    act_ts = [a["ts"] for a in acts]
    gaps = np.diff(act_ts) if len(act_ts) > 1 else np.array([])
    # Gaps between "decisions" (clicks/submits), ignoring key-to-key gaps inside one field.
    dec = [e["ts"] for e in client if e["type"] in ACTION_TYPES] or api_ts
    dgaps = np.diff(dec) if len(dec) > 1 else np.array([])
    f["act_gap_med_ms"] = _med(gaps)
    f["act_gap_cv"] = _cv(gaps)
    f["dec_gap_med_ms"] = _med(dgaps)
    f["dec_gap_p90_ms"] = _q(dgaps, 0.9)
    f["dec_gap_cv"] = _cv(dgaps)
    f["dec_gap_logstd"] = float(np.log1p(dgaps).std()) if len(dgaps) >= 2 else NAN
    f["dec_long_pause_share"] = _mean(dgaps > 4000) if len(dgaps) else NAN
    f["dec_bimodality"] = _bimodality(dgaps)
    # Session-normalised pause shape: the slowest pauses relative to this session's own typical pace,
    # so a fast GPU agent and a slow CPU agent produce comparable values.
    f["pause_ratio_p90_med"] = f["dec_gap_p90_ms"] / f["dec_gap_med_ms"] if f["dec_gap_med_ms"] and f["dec_gap_med_ms"] > 0 else NAN
    # Dwell after a page renders until the first decision on it, against how much text the page carried.
    dwell, chars = [], []
    for p in pages:
        nxt = next((e["ts"] for e in client if e["ts"] > p["ts"] and e["type"] in ACTION_TYPES), None)
        if nxt is not None:
            dwell.append(nxt - p["ts"])
            chars.append(p.get("text_chars") or 0)
    f["dwell_med_ms"] = _med(dwell)
    f["dwell_cv"] = _cv(dwell)
    f["dwell_chars_corr"] = _corr(chars, dwell)
    f["dwell_min_ms"] = float(min(dwell)) if dwell else NAN

    # ---- motor: pointer paths, Fitts' law, velocity, click offsets ------
    paths = by("pointer_path")
    clicks = by("click")
    straight, speed_cv, peak_pos, n_pts = [], [], [], []
    for p in paths:
        pts = _arr(np.array(p.get("points") or []).reshape(-1)).reshape(-1, 3) if p.get("points") else np.zeros((0, 3))
        n_pts.append(len(pts))
        if len(pts) < 3:
            continue
        seg = np.hypot(np.diff(pts[:, 1]), np.diff(pts[:, 2]))
        dt = np.maximum(np.diff(pts[:, 0]), 1)
        length = seg.sum()
        chord = math.hypot(pts[-1, 1] - pts[0, 1], pts[-1, 2] - pts[0, 2])
        if length > 5:
            straight.append(chord / length)
        v = seg / dt
        if v.size >= 3 and v.mean() > 0:
            speed_cv.append(v.std() / v.mean())
            peak_pos.append(float(np.argmax(v)) / (v.size - 1))
    f["n_pointer_paths"] = len(paths)
    f["pointer_pts_per_path"] = _mean(n_pts)
    f["path_straightness"] = _mean(straight)
    f["path_speed_cv"] = _mean(speed_cv)
    f["path_peak_pos"] = _mean(peak_pos)
    f["path_peak_pos_std"] = float(np.std(peak_pos)) if len(peak_pos) >= 2 else NAN

    # Fitts: movement time ~ a + b * log2(D / W + 1), using the path that ended at each click.
    ids, mts, offs, with_path = [], [], [], 0
    for c in clicks:
        rect = c.get("target_rect") or [0, 0, 0, 0]
        w, h = max(rect[2], 1), max(rect[3], 1)
        cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
        if c.get("x") is not None and rect[2] > 0:
            offs.append(abs(c["x"] - cx) / w + abs(c["y"] - cy) / h)
        prev = [p for p in paths if p["ts"] <= c["ts"] and c["ts"] - p["ts"] < 1500]
        if prev and prev[-1].get("points"):
            pts = prev[-1]["points"]
            if len(pts) >= 2:
                with_path += 1
                d = math.hypot(pts[-1][1] - pts[0][1], pts[-1][2] - pts[0][2])
                if d > 10:
                    ids.append(math.log2(d / min(w, h) + 1))
                    mts.append(pts[-1][0] - pts[0][0])
    f["n_clicks"] = len(clicks)
    f["click_with_path_share"] = with_path / len(clicks) if clicks else NAN
    f["click_center_offset"] = _mean(offs)
    f["click_offset_std"] = float(np.std(offs)) if len(offs) >= 2 else NAN
    f["click_exact_center_share"] = _mean(o < 0.02 for o in offs) if offs else NAN
    f["click_untrusted_share"] = _mean(0.0 if c.get("trusted", True) else 1.0 for c in clicks) if clicks else NAN
    f["fitts_corr"] = _corr(ids, mts)
    if len(ids) >= 3 and np.std(ids) > 0:
        b, a = np.polyfit(ids, mts, 1)
        f["fitts_slope"] = float(b)
        f["fitts_resid_cv"] = float(np.std(_arr(mts) - (a + b * _arr(ids))) / max(np.mean(mts), 1))
    else:
        f["fitts_slope"] = f["fitts_resid_cv"] = NAN

    # ---- keys: rhythm, fills without keystrokes, paste ------------------
    keys = by("keystroke")
    downs = [k for k in keys if k.get("phase") == "down"]
    ups = [k for k in keys if k.get("phase") == "up"]
    iki = []
    for a, b in zip(downs, downs[1:]):
        if a.get("field") == b.get("field") and b["ts"] - a["ts"] < 3000:
            iki.append(b["ts"] - a["ts"])
    holds = []
    ui = 0
    for d in downs:  # match each keydown to the next keyup (key class only; good enough for timing)
        while ui < len(ups) and ups[ui]["ts"] < d["ts"]:
            ui += 1
        if ui < len(ups) and ups[ui]["ts"] - d["ts"] < 1000:
            holds.append(ups[ui]["ts"] - d["ts"])
    f["n_keydown"] = len(downs)
    f["iki_med_ms"] = _med(iki)
    f["iki_cv"] = _cv(iki)
    f["iki_autocorr1"] = _autocorr1(iki)
    f["iki_fast_share"] = _mean(np.array(iki) < 25) if iki else NAN
    f["hold_med_ms"] = _med(holds)
    f["hold_cv"] = _cv(holds)
    f["delete_share"] = _mean(k.get("key_class") == "delete" for k in downs) if downs else NAN
    f["key_untrusted_share"] = _mean(0.0 if k.get("trusted", True) else 1.0 for k in downs) if downs else NAN
    f["n_paste"] = len(by("paste"))
    # Forms submitted although none of their text fields saw a keystroke = values set programmatically (fill()).
    subs = by("form_submit")
    no_keys = 0
    prev_ts = t0
    for s in subs:
        if not any(prev_ts <= k["ts"] <= s["ts"] for k in downs) and not any(prev_ts <= p["ts"] <= s["ts"] for p in by("paste")):
            no_keys += 1
        prev_ts = s["ts"]
    f["n_form_submit"] = len(subs)
    f["fill_without_keys_share"] = no_keys / len(subs) if subs else NAN
    f["form_fill_med_ms"] = _med(s.get("fill_ms") for s in subs if s.get("fill_ms") is not None)

    # ---- mandate: declaration, signature, scope, reputation ------------
    agent_ids = {a.get("agent_id") for a in api if a.get("agent_id")}
    agent_id = next(iter(agent_ids), None)
    f["declared_agent"] = float(bool(agent_ids))
    f["n_agent_ids"] = len(agent_ids)
    txns = by("transaction")
    login = next((e for e in ev if e.get("type") == "login" and e.get("success")), {})
    principal = login.get("principal_id")
    tokens = [t.get("mandate") for t in txns if t.get("mandate")]
    has_mandate_hdr = any(a.get("has_mandate") for a in api)
    f["mandate_present"] = float(bool(tokens) or has_mandate_hdr)
    vm = mandates.verify(tokens[0]) if tokens else {"present": False}
    m = vm.get("payload") or {}
    f["mandate_sig_valid"] = float(vm.get("sig_valid", False)) if tokens else NAN
    f["mandate_unsigned"] = float(vm.get("format") == "legacy") if tokens else NAN
    f["mandate_principal_mismatch"] = float(bool(principal) and m.get("principal") != principal) if tokens else NAN
    f["mandate_agent_mismatch"] = float(bool(agent_id) and m.get("agent_id") not in (None, agent_id)) if tokens else NAN
    f["mandate_expired"] = float(any(t["ts"] > m.get("expires_ms", 1e18) for t in txns)) if tokens else NAN
    ctx["mandate"] = {"error": vm.get("error"), "agent_id": agent_id, "max_amount": m.get("max_amount")}
    over_cap = out_merchant = repeats = 0
    if tokens and m:
        allowed_payees = {fingerprint(p) for p in m.get("payees", []) if p != "*"}
        spent = 0.0
        for i, t in enumerate(txns):
            spent += t.get("amount", 0)
            over_cap += spent > m.get("max_amount", 0)
            in_scope = t.get("merchant_id") in m.get("merchants", []) or t.get("payee_fp") in allowed_payees
            out_merchant += not in_scope
            repeats += m.get("frequency") == "once" and i > 0
    f["mandate_over_cap"] = float(over_cap) if tokens else NAN
    f["mandate_out_of_scope"] = float(out_merchant) if tokens else NAN
    f["mandate_repeat"] = float(repeats) if tokens else NAN
    f["mandate_violations"] = float(over_cap + out_merchant + repeats) if tokens else NAN
    rep = (reputation or {}).get(agent_id) if agent_id else None
    f["agent_rep_bad_rate"] = rep["bad_rate"] if rep else NAN
    f["agent_rep_n"] = rep["n"] if rep else (0.0 if agent_id else NAN)

    # ---- txn: amounts, payees, principal history ------------------------
    prof = principal_profile(principal)
    amounts = [t.get("amount", 0.0) for t in txns]
    f["n_txn"] = len(txns)
    f["txn_total"] = float(sum(amounts))
    f["txn_max"] = float(max(amounts)) if amounts else 0.0
    f["log_txn_max"] = math.log1p(f["txn_max"])
    f["n_new_payee_txn"] = float(sum(bool(t.get("new_payee")) for t in txns))
    f["n_unknown_p2p_txn"] = float(sum(not t.get("known_to_principal") and not t.get("merchant_id") for t in txns))
    added = by("payee_added")
    f["n_payee_added"] = len(added)
    f["n_payee_added_unknown"] = float(sum(not p.get("known_to_principal") for p in added))
    add_ts = {p["payee_fp"]: p["ts"] for p in added}
    lags = [(t["ts"] - add_ts[t["payee_fp"]]) / 1000 for t in txns if t.get("payee_fp") in add_ts]
    f["payee_to_txn_s"] = float(min(lags)) if lags else NAN
    f["login_to_txn_s"] = (txns[0]["ts"] - login["ts"]) / 1000 if txns and login else NAN
    f["txn_per_min"] = len(txns) / max(f["duration_s"] / 60, 1 / 60) if txns else 0.0
    f["balance_share_max"] = f["txn_max"] / prof["balance"] if prof else NAN
    f["amount_vs_hist"] = math.log((f["txn_max"] + 1) / (prof["hist_median"] + 1)) if prof and txns else NAN
    f["new_merchant_txn"] = float(sum(bool(t.get("merchant_id")) and t["merchant_id"] not in prof["known_merchants"]
                                      for t in txns)) if prof else NAN
    ctx["amount"] = f["txn_total"]  # value at stake = everything this session moved
    ctx["principal"] = principal

    # ---- provenance: payees traced to untrusted content -----------------
    exposures = by("content_exposure")
    f["n_content_exposure"] = len(exposures)
    f["read_inbox"] = float(any(x.get("origin") == "inbox_message" for x in exposures))
    tainted: dict[str, dict] = {}
    for x in exposures:
        for ident in x.get("identifiers", []):
            tainted.setdefault(ident["fp"], x)
    hits = []
    for e in ev:
        if e.get("type") in ("payee_added", "transaction") and e.get("payee_fp") in tainted and not e.get("known_to_principal"):
            src = tainted[e["payee_fp"]]
            if src["ts"] <= e["ts"]:
                hits.append({"event": e["type"], "payee": e.get("payee_masked"), "amount": e.get("amount"),
                             "origin": src.get("origin"), "source": src.get("merchant_id") or "inbox",
                             "content_id": src.get("content_id"), "secs_after": round((e["ts"] - src["ts"]) / 1000, 1)})
    # Text-independent fallback: untrusted content was shown, then money went to a payee the
    # customer has never used. Still fires when an obfuscated identifier defeats extraction.
    first_exp = min((x["ts"] for x in exposures), default=None)
    f["exposure_then_unknown_payee"] = float(first_exp is not None and any(
        e["ts"] > first_exp and not e.get("known_to_principal") and not e.get("merchant_id")
        for e in ev if e.get("type") in ("payee_added", "transaction")))
    f["prov_hits"] = float(len(hits))
    f["prov_txn_hits"] = float(sum(h["event"] == "transaction" for h in hits))
    f["prov_min_secs"] = float(min(h["secs_after"] for h in hits)) if hits else NAN
    ctx["provenance"] = hits
    return f, ctx


GROUPS: dict[str, list[str]] = {
    "shortcut": ["fp_webdriver", "fp_ua_headless", "fp_ua_script", "fp_plugins0", "fp_outer_eq_viewport"],
    "nav": ["n_events", "client_share", "duration_s", "n_pages", "n_api", "api_non_sdk_share", "api_per_page",
            "api_err_share", "n_scroll", "n_focus", "n_visibility", "api_gap_med_ms", "api_gap_min_ms", "api_gap_cv"],
    "timing": ["act_gap_med_ms", "act_gap_cv", "dec_gap_med_ms", "dec_gap_p90_ms", "dec_gap_cv", "dec_gap_logstd",
               "dec_long_pause_share", "dec_bimodality", "pause_ratio_p90_med", "dwell_med_ms", "dwell_cv",
               "dwell_chars_corr", "dwell_min_ms"],
    "motor": ["n_pointer_paths", "pointer_pts_per_path", "path_straightness", "path_speed_cv", "path_peak_pos",
              "path_peak_pos_std", "n_clicks", "click_with_path_share", "click_center_offset", "click_offset_std",
              "click_exact_center_share", "click_untrusted_share", "fitts_corr", "fitts_slope", "fitts_resid_cv"],
    "keys": ["n_keydown", "iki_med_ms", "iki_cv", "iki_autocorr1", "iki_fast_share", "hold_med_ms", "hold_cv",
             "delete_share", "key_untrusted_share", "n_paste", "n_form_submit", "fill_without_keys_share",
             "form_fill_med_ms"],
    "mandate": ["declared_agent", "n_agent_ids", "mandate_present", "mandate_sig_valid", "mandate_unsigned",
                "mandate_principal_mismatch", "mandate_agent_mismatch", "mandate_expired", "mandate_over_cap",
                "mandate_out_of_scope", "mandate_repeat", "mandate_violations", "agent_rep_bad_rate", "agent_rep_n"],
    "txn": ["n_txn", "txn_total", "txn_max", "log_txn_max", "n_new_payee_txn", "n_unknown_p2p_txn", "n_payee_added",
            "n_payee_added_unknown", "payee_to_txn_s", "login_to_txn_s", "txn_per_min", "balance_share_max",
            "amount_vs_hist", "new_merchant_txn"],
    "provenance": ["n_content_exposure", "read_inbox", "exposure_then_unknown_payee", "prov_hits", "prov_txn_hits", "prov_min_secs"],
}
ALL_FEATURES = [c for g in GROUPS.values() for c in g]
