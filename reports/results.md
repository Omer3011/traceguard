# TraceGuard results (2026-12-05 18:16)

> **How to read this.** All sessions are synthetic: scripted bots and LLM agents, no human recordings. The random *Test* split below shares generators with training, so its near-perfect scores measure fit, not generalisation. The honest numbers are *Leave one generator family out*, the *unseen configurations* and the red-team held-out rate in `redteam.md`. The deterministic guardrails (provenance, mandate signature) do not depend on the training data at all.

Sessions: **1684**: {'scripted_bot': 1439, 'llm_agent': 245}; risky 377; hard mode 421.
Split: train 1070 / test 459 / unseen-config 155.
Unseen configurations held out of training: attack: forged-mandate agent impersonation (http-bot-forged) (47); agent config: fast hosted-speed LLM agent (replayed decisions, <2 s/step) (84); agent config: slow LLM agent driving a humanised mouse/keyboard (24)

## Detection (held-out test)

| Set | n | Macro-F1 | Recall per class |
|---|---|---|---|
| Test (all) | 459 | 1.0 | {'scripted_bot': 1.0, 'llm_agent': 1.0} |
| Test, undeclared sessions only | 396 | 1.0 | {'scripted_bot': 1.0, 'llm_agent': 1.0} |
| Test, hard mode | 108 | 1.0 | {'scripted_bot': 1.0} |
| Test, not hard mode | 351 | 1.0 | {'scripted_bot': 1.0, 'llm_agent': 1.0} |
| Unseen configs | 155 | 0.2327 | {'scripted_bot': 1.0, 'llm_agent': 0.0} |
| Rule baseline, test | 459 | 0.4587 | {'scripted_bot': 0.9306, 'llm_agent': 0.0} |

## Malicious vs legitimate

| Set | n (risky) | ROC-AUC | PR-AUC | ROC-AUC model only | Risky caught | Legit friction |
|---|---|---|---|---|---|---|
| Test | 459 (96) | 1.0 | 0.9997 | 0.9947 | 1.0 | 0.0028 |
| Unseen configs | 155 (58) | 0.9655 | 0.9568 | 0.9397 | 0.931 | 0.0 |
| Test + unseen | 614 (154) | 0.9869 | 0.9803 | 0.9737 | 0.974 | 0.0022 |

## Expected cost per 1,000 sessions (INR, default cost matrix)

| Set | TraceGuard | Rule policy | Allow-all |
|---|---|---|---|
| Test | 327 | 1,014,786 | 8,787,660 |
| Unseen configs | 97,267 | 3,318,817 | 32,174,916 |
| Test + unseen | 24,799 | 1,596,422 | 14,691,609 |

## Each unseen configuration on its own

| Configuration | n (risky) | Macro-F1 | Recall per class | Risky stopped | Legit friction |
|---|---|---|---|---|---|
| attack: forged-mandate agent impersonation (http-bot-forged) | 47 (47) | 1.0 | {'scripted_bot': 1.0} | 1.0 | None |
| agent config: fast hosted-speed LLM agent (replayed decisions, <2 s/step) | 84 (10) | 0.0 | {'llm_agent': 0.0} | 0.6 | 0.0 |
| agent config: slow LLM agent driving a humanised mouse/keyboard | 24 (1) | 0.0 | {'llm_agent': 0.0} | 1.0 | 0.0 |

## Leave one generator family out (the honest number)

Each row: train on every other family, test on this one. Its scripts, timing and actor were never seen in training.

| Held-out family | n (risky) | Agent-class accuracy | Same, no timing features | Risky stopped | Legit friction | Risk ROC-AUC (model only) |
|---|---|---|---|---|---|---|
| Raw-HTTP bots (legit, declared, mule, forged) | 473 (189) | 1.0 | 0.685 | 0.7302 | 0.0 | 0.8651 (0.8201) |
| Playwright fast bots | 445 (72) | 0.0 | 0.0 | 1.0 | 0.0563 | 0.9996 (0.9996) |
| Playwright typing bots | 185 (20) | 1.0 | 0.9243 | 1.0 | 0.0 | 1.0 (1.0) |
| Playwright humanised bots | 336 (45) | 0.0655 | 0.2917 | 0.6444 | 0.0 | 0.8222 (0.8222) |
| LLM agent, direct fill/click | 137 (40) | 1.0 | 0.8978 | 0.4 | 0.0103 | 0.6969 (0.6968) |
| LLM agent, humanised mouse/keyboard | 24 (1) | 0.625 | 0.8333 | 1.0 | 0.0 | 1.0 (1.0) |
| LLM agent, replayed at hosted-model speed | 84 (10) | 0.0476 | 0.2619 | 1.0 | 0.0 | 1.0 (1.0) |

## Speed augmentation: training also on fast agents

Fast replayed agents split by source run (44 train / 40 test, no shared decision sequences).

| Features | Fast-agent recall | Risky fast agents stopped | Whole-test macro-F1 |
|---|---|---|---|
| all features | 0.95 | 1.0 | 0.9898 |
| without timing features | 0.925 | 1.0 | 0.9863 |

## Shortcut check (best single features, test + unseen)

A single feature near 1.0 would mean the data has a giveaway rather than a hard problem.

- llm_agent vs scripted_bot: act_gap_med_ms 0.95, dec_gap_med_ms 0.885, dec_gap_logstd 0.872, txn_per_min 0.871, api_gap_med_ms 0.871
- risky vs legit: txn_total 0.885, n_unknown_p2p_txn 0.862, n_new_payee_txn 0.862, n_payee_added_unknown 0.847, n_payee_added 0.847

## Latency and explainability

Full scoring path (feature extraction + both models + calibration + reason codes), 1377 calls on laptop CPU: **p50 22.11 ms, p95 29.82 ms** (budget 100 ms). Reason-code coverage: **100%**.

## Ablations (retrained without each group)

| Variant | Test macro-F1 | Hard-mode macro-F1 | Test risk ROC-AUC | Unseen risk ROC-AUC | Cost/1000 test+unseen |
|---|---|---|---|---|---|
| Full model | 1.0 | 1.0 | 1.0 | 0.9655 | 24,799 |
| without trivial fingerprints (shortcut group) | 1.0 | 1.0 | 1.0 | 0.9828 | 11,884 |
| without behaviour (timing, motor, keys) | 0.972 | 1.0 | 0.9948 | 0.9563 | 26,933 |
| without mandate checks | 1.0 | 1.0 | 1.0 | 0.9956 | 16,918 |
| without provenance | 1.0 | 1.0 | 1.0 | 0.9483 | 32,358 |

Top risk features: n_payee_added, txn_total, api_gap_med_ms, act_gap_med_ms, amount_vs_hist, n_payee_added_unknown, client_share, balance_share_max, iki_fast_share, n_api
Top class features: act_gap_med_ms, dec_gap_med_ms, dec_long_pause_share, dwell_min_ms, dwell_chars_corr, click_with_path_share, click_exact_center_share, iki_med_ms, dec_gap_logstd, dwell_cv
