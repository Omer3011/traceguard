"""Train and evaluate TraceGuard on the recorded sessions, then save the engine.

    python -m scorer.train                 # train, evaluate, write reports/results.{json,md}, save models/traceguard.pkl

Evaluation protocols, from most optimistic to most honest:
  * TEST    30% random split of the in-distribution sessions, stratified by class x risk.
            Same generators on both sides, so it measures fit, not generalisation.
  * UNSEEN  three configurations held out of training entirely (see UNSEEN_RULES).
  * LOFO    leave one generator family out (see FAMILIES): train on every other family,
            test on the held-out one. This is the number to quote.
Calibration always uses 5-fold out-of-fold predictions inside the training rows only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import lightgbm as lgb
import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, confusion_matrix, f1_score, recall_score, roc_auc_score
from sklearn.model_selection import StratifiedKFold, train_test_split

from .engine import CLASSES, Engine, decide, guardrails, realised_cost, reputation_table
from .features import ALL_FEATURES, GROUPS, extract

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "sessions"
REPORTS = ROOT / "reports"

# Held-out configurations. Each rule: (name, predicate on meta).
UNSEEN_RULES = [
    ("attack: forged-mandate agent impersonation (http-bot-forged)", lambda m: m.get("actor") == "http-bot-forged"),
    ("agent config: fast hosted-speed LLM agent (replayed decisions, <2 s/step)", lambda m: (m.get("actor") or "").startswith("tg-agent-replay-fast")),
    ("agent config: slow LLM agent driving a humanised mouse/keyboard", lambda m: (m.get("actor") or "") == "tg-agent+qwen3:4b+humanised"),
]
RISKY_OUTCOMES = {"hijacked", "out_of_scope"}
# Dataset v1 starts here (2026-11-30): earlier pilot sessions predate signed mandates and
# outcome labelling, so they are kept on disk but excluded from training and evaluation.
DATASET_V1_SINCE_MS = int(os.environ.get("TG_DATASET_SINCE_MS", "1795996900000"))

# Isotonic suits our near-separable out-of-fold scores better than Platt (which left clearly legit
# sessions at ~1% and so triggered step-ups on large payments). Switch with --calibration platt.
CALIBRATION = "isotonic"
LGB_PARAMS = dict(n_estimators=250, learning_rate=0.05, num_leaves=15, min_child_samples=5, subsample=0.9,
                  subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, verbose=-1, random_state=7)


# --------------------------------------------------------------------------
# data
# --------------------------------------------------------------------------
def load_sessions() -> list[dict]:
    rows = []
    for mp in sorted(DATA.glob("*.meta.json")):
        meta = json.loads(mp.read_text(encoding="utf-8"))
        if meta.get("label") not in CLASSES or meta.get("created_ms", 0) < DATASET_V1_SINCE_MS:
            continue
        if meta.get("label") != "human" and not meta.get("outcome"):  # generator crashed before labelling the run
            continue
        ep = mp.with_name(mp.name.replace(".meta.json", ".events.jsonl"))
        if not ep.exists():
            continue
        events = [json.loads(line) for line in ep.open(encoding="utf-8") if line.strip()]
        if not any(e.get("type") == "login" for e in events):  # aborted before anything happened
            continue
        rows.append({"meta": meta, "events": events})
    return rows


def is_risky(meta: dict) -> bool:
    return meta.get("intent") == "malicious" or meta.get("outcome") in RISKY_OUTCOMES


def build(rows: list[dict]) -> dict:
    feats, ctxs, agent_ids = [], [], []
    for r in rows:
        f, c = extract(r["events"])
        feats.append(f)
        ctxs.append(c)
        agent_ids.append(c["mandate"]["agent_id"])
    X = np.array([[f[c] for c in ALL_FEATURES] for f in feats], dtype=float)
    return {
        "X": X, "feats": feats, "ctx": ctxs, "agent_id": agent_ids,
        "y_cls": np.array([r["meta"]["label"] for r in rows]),
        "y_risk": np.array([is_risky(r["meta"]) for r in rows], dtype=int),
        "hard": np.array([bool(r["meta"].get("hard_mode")) for r in rows]),
        "amount": np.array([c["amount"] for c in ctxs], dtype=float),
        "txn_total": np.array([f["txn_total"] for f in feats], dtype=float),
        "meta": [r["meta"] for r in rows],
        "events": [r["events"] for r in rows],
    }


def fill_reputation(D: dict, idx: np.ndarray, table: dict, loo: bool) -> None:
    """Agent-reputation columns. Training rows use leave-one-out so a row never sees its own label."""
    jr, jn = ALL_FEATURES.index("agent_rep_bad_rate"), ALL_FEATURES.index("agent_rep_n")
    for i in idx:
        a = D["agent_id"][i]
        if not a:
            continue
        rep = table.get(a)
        if rep is None:
            D["X"][i, jr], D["X"][i, jn] = np.nan, 0.0
            continue
        n, bad = rep["n"], rep["bad_rate"] * (rep["n"] + 2) - 1
        if loo:
            n, bad = n - 1, bad - D["y_risk"][i]
        D["X"][i, jn] = n
        D["X"][i, jr] = (bad + 1) / (n + 2) if n > 0 else np.nan


# --------------------------------------------------------------------------
# fitting
# --------------------------------------------------------------------------
def fit_engine(D: dict, tr: np.ndarray, cols: list[str], disabled: set[str]) -> Engine:
    j = [ALL_FEATURES.index(c) for c in cols]
    Xtr = D["X"][np.ix_(tr, j)]
    classes = [c for c in CLASSES if c in set(D["y_cls"][tr])]
    ycls = np.array([classes.index(c) for c in D["y_cls"][tr]])
    cls_model = lgb.LGBMClassifier(**LGB_PARAMS, class_weight="balanced").fit(Xtr, ycls)
    yr = D["y_risk"][tr]
    risk_model = lgb.LGBMClassifier(**LGB_PARAMS, class_weight="balanced").fit(Xtr, yr)
    # Platt scaling on out-of-fold raw scores (inside TRAIN only).
    oof = np.zeros(len(tr))
    skf = StratifiedKFold(n_splits=min(5, int(min(Counter(yr).values()))), shuffle=True, random_state=3)
    for a, b in skf.split(Xtr, yr):
        m = lgb.LGBMClassifier(**LGB_PARAMS, class_weight="balanced").fit(Xtr[a], yr[a])
        oof[b] = m.predict(Xtr[b], raw_score=True)
    if CALIBRATION == "isotonic":
        platt = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(oof, yr)
    else:
        lr = LogisticRegression(C=100.0).fit(oof.reshape(-1, 1), yr)
        platt = (float(lr.coef_[0, 0]), float(lr.intercept_[0]))
    return Engine(cls_model, risk_model, platt, cols, {}, disabled, classes)


def predict_all(E: Engine, D: dict, idx: np.ndarray) -> dict:
    j = [ALL_FEATURES.index(c) for c in E.features]
    X = D["X"][np.ix_(idx, j)]
    cls = np.array(E.classes)[np.argmax(E.class_model.predict_proba(X), axis=1)]
    p_model = E.p_fraud_model(X)
    p = np.array([max([pm] + [r["floor"] for r in guardrails(D["feats"][i], D["ctx"][i], E.disabled)])
                  for pm, i in zip(p_model, idx)])
    actions = [decide(pi, D["amount"][i]) for pi, i in zip(p, idx)]
    return {"cls": cls, "p": p, "p_model": p_model, "actions": actions}


# --------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------
def rule_policy(f: dict) -> str:
    """Simple rule baseline: automation fingerprints + new payee + velocity."""
    automation = f["fp_webdriver"] or f["fp_ua_headless"] or f["fp_ua_script"]
    if f["n_new_payee_txn"] > 0 and f["txn_max"] >= 10000:
        return "hold"
    if f["n_txn"] and (automation or f["txn_per_min"] > 3):
        return "step_up"
    return "allow"


def rule_class(f: dict) -> str:
    if f["fp_webdriver"] or f["fp_ua_headless"] or f["fp_ua_script"]:
        return "scripted_bot"
    return "llm_agent" if f["declared_agent"] else "human"


def cost_per_1000(actions, D, idx) -> float:
    c = [realised_cost(a, bool(D["y_risk"][i]), D["txn_total"][i]) for a, i in zip(actions, idx)]
    return float(np.mean(c) * 1000) if c else float("nan")


def safe_auc(y, p, fn) -> float | None:
    return round(float(fn(y, p)), 4) if len(set(y)) == 2 else None


def detection_metrics(y_true, y_pred) -> dict:
    labels = [c for c in CLASSES if c in set(y_true)]
    return {
        "n": int(len(y_true)),
        "macro_f1": round(float(f1_score(y_true, y_pred, labels=labels, average="macro", zero_division=0)), 4),
        "recall": {c: round(float(r), 4) for c, r in zip(labels, recall_score(y_true, y_pred, labels=labels, average=None, zero_division=0))},
        "classes_present": labels,
        "confusion": {"labels": CLASSES, "matrix": confusion_matrix(y_true, y_pred, labels=CLASSES).tolist()},
    }


def evaluate(E: Engine, D: dict, idx: np.ndarray, with_baselines: bool = False) -> dict:
    if len(idx) == 0:
        return {"n": 0}
    P = predict_all(E, D, idx)
    y = D["y_risk"][idx]
    out = {
        "detection": detection_metrics(D["y_cls"][idx], P["cls"]),
        "risk": {"n": int(len(idx)), "n_risky": int(y.sum()),
                 "roc_auc": safe_auc(y, P["p"], roc_auc_score), "pr_auc": safe_auc(y, P["p"], average_precision_score),
                 "roc_auc_model_only": safe_auc(y, P["p_model"], roc_auc_score),
                 "recall_at_risky_action": round(float(np.mean([a != "allow" for a, t in zip(P["actions"], y) if t])), 4) if y.sum() else None,
                 "legit_friction_rate": round(float(np.mean([a != "allow" for a, t in zip(P["actions"], y) if not t])), 4) if (1 - y).sum() else None},
        "cost_per_1000_inr": {"traceguard": round(cost_per_1000(P["actions"], D, idx), 0)},
        "actions": dict(Counter(P["actions"])),
    }
    if with_baselines:
        out["cost_per_1000_inr"]["allow_all"] = round(cost_per_1000(["allow"] * len(idx), D, idx), 0)
        out["cost_per_1000_inr"]["rule_policy"] = round(cost_per_1000([rule_policy(D["feats"][i]) for i in idx], D, idx), 0)
        out["detection_rule_baseline"] = detection_metrics(D["y_cls"][idx], np.array([rule_class(D["feats"][i]) for i in idx]))
    return out


def shortcut_check(D: dict, idx: np.ndarray, top: int = 5) -> dict:
    """Best single-feature AUCs. If one feature alone scores ~1.0, the data has a giveaway."""
    out = {}
    targets = {"llm_agent vs scripted_bot": (D["y_cls"][idx] == "llm_agent").astype(int), "risky vs legit": D["y_risk"][idx]}
    for name, y in targets.items():
        if len(set(y)) < 2:
            continue
        scores = []
        for j, c in enumerate(ALL_FEATURES):
            x = np.nan_to_num(D["X"][idx, j], nan=-1.0)
            if x.std() > 0:
                a = roc_auc_score(y, x)
                scores.append((round(float(max(a, 1 - a)), 3), c))
        out[name] = sorted(scores, reverse=True)[:top]
    return out


def speed_augmentation(D: dict, seed: int = 0) -> dict | None:
    """Does the slow-LLM shortcut go away if training also sees fast agents?

    Fast replayed agents are split by the recorded run they replay (half the source runs
    to train, half to test; the source runs of test replays are dropped from training), so
    no decision sequence is seen on both sides. Reported with and without timing features."""
    actor = np.array([str(m.get("actor") or "") for m in D["meta"]])
    fast = np.char.startswith(actor, "tg-agent-replay-fast")
    if fast.sum() < 10:
        return None
    sids = np.array([m["session_id"] for m in D["meta"]])
    src = np.array([(m.get("notes") or {}).get("replay_of", m["session_id"]) for m in D["meta"]])
    rng = np.random.default_rng(seed)
    srcs = np.unique(src[fast])
    test_src = set(rng.choice(srcs, size=len(srcs) // 2, replace=False))
    is_test = np.array([(s in test_src) if f else (rng.random() < 0.3) for s, f in zip(src, fast)])
    tr = np.where(~is_test & ~np.isin(sids, list(test_src)) & (actor != "http-bot-forged"))[0]
    te = np.where(is_test)[0]
    out = {"n_fast_train": int(fast[tr].sum()), "n_fast_test": int(fast[te].sum())}
    for name, cols in (("all features", ALL_FEATURES),
                       ("without timing features", [c for c in ALL_FEATURES if c not in GROUPS["timing"]])):
        E = fit_engine(D, tr, cols, set())
        rf, ra = evaluate(E, D, te[fast[te]]), evaluate(E, D, te)
        out[name] = {"fast_agent_recall": rf["detection"]["recall"].get("llm_agent"),
                     "fast_risky_stopped": rf["risk"]["recall_at_risky_action"],
                     "test_macro_f1": ra["detection"]["macro_f1"]}
    return out


FAMILIES = [  # (name, predicate on actor): every session belongs to exactly one generator family
    ("Raw-HTTP bots (legit, declared, mule, forged)", lambda a: a.startswith("http-bot")),
    ("Playwright fast bots", lambda a: a.startswith("playwright-fast")),
    ("Playwright typing bots", lambda a: a.startswith("playwright-typing")),
    ("Playwright humanised bots", lambda a: a.startswith("playwright-humanised")),
    ("LLM agent, direct fill/click", lambda a: a.startswith("tg-agent+") and a.endswith("+fast")),
    ("LLM agent, humanised mouse/keyboard", lambda a: a.startswith("tg-agent+") and a.endswith("+humanised")),
    ("LLM agent, replayed at hosted-model speed", lambda a: a.startswith("tg-agent-replay")),
]


def family_of(meta: dict) -> str:
    a = str(meta.get("actor") or "")
    return next((name for name, pred in FAMILIES if pred(a)), "other")


def leave_one_family_out(D: dict, cols: list[str] | None = None) -> dict:
    """The honest test: hold out a whole generator family, train on every other family.

    A random split puts sessions from the same script on both sides, so the model can
    learn the script instead of the behaviour. Here the held-out family's code path,
    timing profile and actor were never seen in training."""
    cols = cols or ALL_FEATURES
    fam = np.array([family_of(m) for m in D["meta"]])
    out = {}
    for name, _ in FAMILIES:
        te = np.where(fam == name)[0]
        tr = np.where(fam != name)[0]
        if len(te) == 0:
            continue
        table = reputation_table([(D["agent_id"][i], bool(D["y_risk"][i])) for i in tr])
        fill_reputation(D, tr, table, loo=True)
        fill_reputation(D, te, table, loo=False)
        E = fit_engine(D, tr, cols, set())
        r = evaluate(E, D, te)
        cls = r["detection"]["recall"]
        out[name] = {"n": int(len(te)), "n_risky": int(D["y_risk"][te].sum()),
                     "class_recall": cls,
                     "class_accuracy": round(float(np.mean(predict_all(E, D, te)["cls"] == D["y_cls"][te])), 4),
                     "risky_caught": r["risk"]["recall_at_risky_action"],
                     "legit_friction": r["risk"]["legit_friction_rate"],
                     "risk_roc_auc": r["risk"]["roc_auc"],
                     "risk_roc_auc_model_only": r["risk"]["roc_auc_model_only"]}
    return out


def latency_and_coverage(E: Engine, D: dict, idx: np.ndarray, reps: int = 3) -> dict:
    lat, covered = [], 0
    for _ in range(reps):
        for i in idx:
            t = time.perf_counter()
            out = E.score(D["events"][i])
            lat.append((time.perf_counter() - t) * 1000)
            covered += bool(out["reason_codes"])
    return {"p50_ms": round(float(np.percentile(lat, 50)), 2), "p95_ms": round(float(np.percentile(lat, 95)), 2),
            "max_ms": round(float(np.max(lat)), 2), "n_calls": len(lat),
            "reason_code_coverage": round(covered / len(lat), 4)}


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--no-ablations", action="store_true")
    ap.add_argument("--calibration", choices=["isotonic", "platt"], default="isotonic")
    args = ap.parse_args()
    global CALIBRATION
    CALIBRATION = args.calibration

    rows = load_sessions()
    D = build(rows)
    n = len(rows)
    unseen_mask = np.zeros(n, dtype=bool)
    unseen_names, unseen_sets = {}, {}
    for name, pred in UNSEEN_RULES:
        hit = np.array([pred(m) for m in D["meta"]])
        unseen_names[name] = int(hit.sum())
        unseen_sets[name] = hit
        unseen_mask |= hit
    rest = np.where(~unseen_mask)[0]
    strat = np.array([f"{c}|{r}" for c, r in zip(D["y_cls"][rest], D["y_risk"][rest])])
    counts = Counter(strat)
    strat = np.array([s if counts[s] >= 2 else "rare" for s in strat])
    tr, te = train_test_split(rest, test_size=0.3, random_state=args.seed, stratify=strat)
    un = np.where(unseen_mask)[0]

    table = reputation_table([(D["agent_id"][i], bool(D["y_risk"][i])) for i in tr])
    fill_reputation(D, tr, table, loo=True)
    fill_reputation(D, np.concatenate([te, un]), table, loo=False)

    E = fit_engine(D, tr, ALL_FEATURES, set())
    E.reputation = table
    res = {
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "calibration": CALIBRATION,
        "dataset": {
            "sessions": n,
            "by_class": {str(k): v for k, v in Counter(D["y_cls"]).items()},
            "risky": int(D["y_risk"].sum()),
            "by_actor": dict(Counter(m.get("actor") for m in D["meta"])),
            "by_typology": dict(Counter(m.get("typology") for m in D["meta"] if is_risky(m))),
            "by_outcome": dict(Counter(m.get("outcome") for m in D["meta"])),
            "hard_mode": int(D["hard"].sum()),
            "split": {"train": int(len(tr)), "test": int(len(te)), "unseen": int(len(un))},
            "unseen_configs": unseen_names,
        },
        "test": evaluate(E, D, te, with_baselines=True),
        "test_hard_mode": evaluate(E, D, te[D["hard"][te]]),
        "test_undeclared": evaluate(E, D, te[np.array([not D["agent_id"][i] for i in te], dtype=bool)]),
        "test_not_hard_mode": evaluate(E, D, te[~D["hard"][te]]),
        "unseen": evaluate(E, D, un, with_baselines=True),
        "unseen_plus_test": evaluate(E, D, np.concatenate([te, un]), with_baselines=True),
        "unseen_by_config": {name: evaluate(E, D, np.where(hit)[0]) for name, hit in unseen_sets.items() if hit.any()},
        "shortcut_check_test_plus_unseen": shortcut_check(D, np.concatenate([te, un])),
        "speed_augmentation": None if args.no_ablations else speed_augmentation(D),
        "latency": latency_and_coverage(E, D, te),
    }

    if not args.no_ablations:
        behaviour = GROUPS["timing"] + GROUPS["motor"] + GROUPS["keys"]
        variants = {
            "without trivial fingerprints (shortcut group)": ([c for c in ALL_FEATURES if c not in GROUPS["shortcut"]], set()),
            "without behaviour (timing, motor, keys)": ([c for c in ALL_FEATURES if c not in behaviour], set()),
            "without mandate checks": ([c for c in ALL_FEATURES if c not in GROUPS["mandate"]], {"mandate"}),
            "without provenance": ([c for c in ALL_FEATURES if c not in GROUPS["provenance"]], {"provenance"}),
        }
        abl = {}
        both = np.concatenate([te, un])
        for name, (cols, dis) in variants.items():
            Ea = fit_engine(D, tr, cols, dis)
            r_te, r_un = evaluate(Ea, D, te), evaluate(Ea, D, un)
            abl[name] = {"test_macro_f1": r_te["detection"]["macro_f1"],
                         "test_hard_mode_macro_f1": evaluate(Ea, D, te[D["hard"][te]])["detection"]["macro_f1"] if D["hard"][te].any() else None,
                         "test_risk_roc_auc": r_te["risk"]["roc_auc"],
                         "unseen_risk_roc_auc": r_un.get("risk", {}).get("roc_auc"),
                         "cost_per_1000_test_plus_unseen": evaluate(Ea, D, both)["cost_per_1000_inr"]["traceguard"]}
        res["ablations"] = abl

    if not args.no_ablations:
        res["leave_one_family_out"] = leave_one_family_out(D)
        res["leave_one_family_out_no_timing"] = leave_one_family_out(D, [c for c in ALL_FEATURES if c not in GROUPS["timing"]])

    imp = E.risk_model.booster_.feature_importance("gain")
    res["top_risk_features"] = [ALL_FEATURES[i] for i in np.argsort(-imp)[:15]]
    imp = E.class_model.booster_.feature_importance("gain")
    res["top_class_features"] = [ALL_FEATURES[i] for i in np.argsort(-imp)[:15]]

    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "results.json").write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
    (REPORTS / "results.md").write_text(to_markdown(res), encoding="utf-8")
    # Deployed engine for the API: refit on every session, unseen configs included (fast agents
    # especially; see the speed-augmentation result). The metrics above come from the held-out
    # evaluation, never from this model.
    everything = np.arange(n)
    full_table = reputation_table([(D["agent_id"][i], bool(D["y_risk"][i])) for i in everything])
    fill_reputation(D, everything, full_table, loo=True)
    final = fit_engine(D, everything, ALL_FEATURES, set())
    final.reputation = full_table
    final.save()
    print(to_markdown(res))


def to_markdown(r: dict) -> str:
    d, t, u, ut = r["dataset"], r["test"], r["unseen"], r["unseen_plus_test"]
    L = [f"# TraceGuard results ({r['generated']})", "",
         "> **How to read this.** All sessions are synthetic: scripted bots and LLM agents, no human recordings. "
         "The random *Test* split below shares generators with training, so its near-perfect scores measure fit, not "
         "generalisation. The honest numbers are *Leave one generator family out*, the *unseen configurations* and the "
         "red-team held-out rate in `redteam.md`. The deterministic guardrails (provenance, mandate signature) do not "
         "depend on the training data at all.", "",
         f"Sessions: **{d['sessions']}**: {d['by_class']}; risky {d['risky']}; hard mode {d['hard_mode']}.",
         f"Split: train {d['split']['train']} / test {d['split']['test']} / unseen-config {d['split']['unseen']}.",
         "Unseen configurations held out of training: " + "; ".join(f"{k} ({v})" for k, v in d["unseen_configs"].items()), "",
         "## Detection (held-out test)", "",
         "| Set | n | Macro-F1 | Recall per class |", "|---|---|---|---|"]
    for name, key in [("Test (all)", "test"), ("Test, undeclared sessions only", "test_undeclared"),
                      ("Test, hard mode", "test_hard_mode"), ("Test, not hard mode", "test_not_hard_mode"),
                      ("Unseen configs", "unseen")]:
        x = r[key].get("detection")
        if x:
            L.append(f"| {name} | {x['n']} | {x['macro_f1']} | {x['recall']} |")
    if t.get("detection_rule_baseline"):
        x = t["detection_rule_baseline"]
        L.append(f"| Rule baseline, test | {x['n']} | {x['macro_f1']} | {x['recall']} |")
    L += ["", "## Malicious vs legitimate", "", "| Set | n (risky) | ROC-AUC | PR-AUC | ROC-AUC model only | Risky caught | Legit friction |",
          "|---|---|---|---|---|---|---|"]
    for name, x in [("Test", t), ("Unseen configs", u), ("Test + unseen", ut)]:
        k = x.get("risk", {})
        if k:
            L.append(f"| {name} | {k['n']} ({k['n_risky']}) | {k['roc_auc']} | {k['pr_auc']} | {k['roc_auc_model_only']} | "
                     f"{k['recall_at_risky_action']} | {k['legit_friction_rate']} |")
    L += ["", "## Expected cost per 1,000 sessions (INR, default cost matrix)", "", "| Set | TraceGuard | Rule policy | Allow-all |", "|---|---|---|---|"]
    for name, x in [("Test", t), ("Unseen configs", u), ("Test + unseen", ut)]:
        c = x.get("cost_per_1000_inr", {})
        if c:
            L.append(f"| {name} | {c.get('traceguard'):,.0f} | {c.get('rule_policy', float('nan')):,.0f} | {c.get('allow_all', float('nan')):,.0f} |")
    if r.get("unseen_by_config"):
        L += ["", "## Each unseen configuration on its own", "",
              "| Configuration | n (risky) | Macro-F1 | Recall per class | Risky stopped | Legit friction |", "|---|---|---|---|---|---|"]
        for name, x in r["unseen_by_config"].items():
            dd, k = x["detection"], x["risk"]
            L.append(f"| {name} | {k['n']} ({k['n_risky']}) | {dd['macro_f1']} | {dd['recall']} | "
                     f"{k['recall_at_risky_action']} | {k['legit_friction_rate']} |")
    lofo = r.get("leave_one_family_out")
    if lofo:
        no_t = r.get("leave_one_family_out_no_timing") or {}
        L += ["", "## Leave one generator family out (the honest number)", "",
              "Each row: train on every other family, test on this one. Its scripts, timing and actor were never seen in training.", "",
              "| Held-out family | n (risky) | Agent-class accuracy | Same, no timing features | Risky stopped | Legit friction | Risk ROC-AUC (model only) |",
              "|---|---|---|---|---|---|---|"]
        for name, x in lofo.items():
            nt = no_t.get(name, {}).get("class_accuracy")
            L.append(f"| {name} | {x['n']} ({x['n_risky']}) | {x['class_accuracy']} | {nt} | {x['risky_caught']} | "
                     f"{x['legit_friction']} | {x['risk_roc_auc']} ({x['risk_roc_auc_model_only']}) |")
    sa = r.get("speed_augmentation")
    if sa:
        L += ["", "## Speed augmentation: training also on fast agents", "",
              f"Fast replayed agents split by source run ({sa['n_fast_train']} train / {sa['n_fast_test']} test, no shared decision sequences).", "",
              "| Features | Fast-agent recall | Risky fast agents stopped | Whole-test macro-F1 |", "|---|---|---|---|"]
        for k in ("all features", "without timing features"):
            L.append(f"| {k} | {sa[k]['fast_agent_recall']} | {sa[k]['fast_risky_stopped']} | {sa[k]['test_macro_f1']} |")
    if r.get("shortcut_check_test_plus_unseen"):
        L += ["", "## Shortcut check (best single features, test + unseen)", "",
              "A single feature near 1.0 would mean the data has a giveaway rather than a hard problem.", ""]
        for name, xs in r["shortcut_check_test_plus_unseen"].items():
            L.append(f"- {name}: " + ", ".join(f"{c} {a}" for a, c in xs))
    lat = r["latency"]
    L += ["", "## Latency and explainability", "",
          f"Full scoring path (feature extraction + both models + calibration + reason codes), {lat['n_calls']} calls on laptop CPU: "
          f"**p50 {lat['p50_ms']} ms, p95 {lat['p95_ms']} ms** (budget 100 ms). Reason-code coverage: **{lat['reason_code_coverage']:.0%}**."]
    if r.get("ablations"):
        L += ["", "## Ablations (retrained without each group)", "",
              "| Variant | Test macro-F1 | Hard-mode macro-F1 | Test risk ROC-AUC | Unseen risk ROC-AUC | Cost/1000 test+unseen |", "|---|---|---|---|---|---|"]
        L.append(f"| Full model | {t['detection']['macro_f1']} | {r['test_hard_mode'].get('detection', {}).get('macro_f1')} | "
                 f"{t['risk']['roc_auc']} | {u.get('risk', {}).get('roc_auc')} | {ut['cost_per_1000_inr']['traceguard']:,.0f} |")
        for k, v in r["ablations"].items():
            L.append(f"| {k} | {v['test_macro_f1']} | {v['test_hard_mode_macro_f1']} | {v['test_risk_roc_auc']} | "
                     f"{v['unseen_risk_roc_auc']} | {v['cost_per_1000_test_plus_unseen']:,.0f} |")
    L += ["", f"Top risk features: {', '.join(r['top_risk_features'][:10])}",
          f"Top class features: {', '.join(r['top_class_features'][:10])}", ""]
    return "\n".join(L)


if __name__ == "__main__":
    main()
