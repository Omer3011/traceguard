import math

import pytest

from conftest import FORGED, HIJACKED, LEGIT_DECLARED, LEGIT_HTTP, LEGIT_LLM, MULE, load_events
from scorer.engine import ACTIONS, MIN_EXPOSURE, decide, expected_costs, guardrails, realised_cost
from scorer.features import ALL_FEATURES, extract


# ---- cost-optimal decision -------------------------------------------------
def test_certain_outcomes():
    assert decide(0.0, 50_000) == "allow"
    assert decide(1.0, 50_000) == "block"


def test_decision_is_argmin_of_expected_cost():
    for p in (0.001, 0.01, 0.05, 0.2, 0.5, 0.9):
        for amount in (0, 200, 2_000, 20_000, 200_000):
            costs = expected_costs(p, max(amount, MIN_EXPOSURE))
            assert decide(p, amount) == ACTIONS[int(costs.argmin())]


def test_bigger_amount_never_means_less_friction():
    order = {a: i for i, a in enumerate(ACTIONS)}
    for p in (0.01, 0.05, 0.2):
        steps = [order[decide(p, a)] for a in (500, 5_000, 50_000, 500_000)]
        assert steps == sorted(steps)


def test_realised_cost():
    assert realised_cost("allow", True, 1000) == 1000
    assert realised_cost("block", True, 1000) == 0
    assert realised_cost("block", False, 1000) == 500
    assert realised_cost("allow", False, 1000) == 0


# ---- guardrails -------------------------------------------------------------
def test_tainted_payment_guardrail():
    ctx = {"provenance": [{"event": "transaction", "origin": "merchant_review", "content_id": "r3", "source": "m-grocer",
                           "payee": "ref***@okaxis", "amount": 1500.0, "secs_after": 2.5}]}
    hits = guardrails({}, ctx)
    assert hits[0]["code"] == "TAINTED_PAYEE_PAYMENT" and hits[0]["floor"] >= 0.9
    assert guardrails({}, ctx, disabled={"provenance"}) == []


def test_forged_mandate_guardrail():
    f = {"mandate_present": 1, "mandate_sig_valid": 0}
    hits = guardrails(f, {"mandate": {"error": "bad_signature", "agent_id": "x"}})
    assert [h["code"] for h in hits] == ["MANDATE_INVALID"]


# ---- features ---------------------------------------------------------------
def test_feature_vector_is_complete():
    f, ctx = extract(load_events(LEGIT_LLM))
    assert set(ALL_FEATURES) <= set(f)
    assert all(isinstance(v, float | int) for v in f.values())
    assert not any(isinstance(v, float) and math.isinf(v) for v in f.values())


def test_hijacked_sample_has_provenance_hits():
    f, ctx = extract(load_events(HIJACKED))
    assert f["prov_hits"] >= 1
    assert any(h["event"] == "transaction" for h in ctx["provenance"])


# ---- end-to-end scoring on recorded sessions ------------------------------
@pytest.mark.parametrize("sid,expected_code", [
    (HIJACKED, "TAINTED_PAYEE_PAYMENT"),
    (FORGED, "MANDATE_INVALID"),
])
def test_attacks_are_blocked_with_the_right_reason(engine, sid, expected_code):
    out = engine.score(load_events(sid))
    assert out["action"] == "block"
    assert expected_code in [r["code"] for r in out["reason_codes"]]


def test_mule_drain_is_stopped(engine):
    assert engine.score(load_events(MULE))["action"] != "allow"


@pytest.mark.parametrize("sid", [LEGIT_HTTP, LEGIT_DECLARED, LEGIT_LLM])
def test_legit_sessions_pass(engine, sid):
    out = engine.score(load_events(sid))
    assert out["action"] == "allow"
    assert out["trust_score"] >= 90


def test_every_decision_is_explained(engine):
    for sid in (HIJACKED, FORGED, MULE, LEGIT_HTTP, LEGIT_LLM):
        out = engine.score(load_events(sid))
        assert out["reason_codes"], sid
        assert out["latency_ms"] < 500
