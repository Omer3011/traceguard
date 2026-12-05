from fastapi.testclient import TestClient

from conftest import HIJACKED, LEGIT_LLM, load_events
from scorer.api import app

client = TestClient(app)


def test_score_list_payload():
    r = client.post("/score", json=load_events(HIJACKED))
    assert r.status_code == 200
    body = r.json()
    assert body["action"] == "block"
    assert body["session_id"] == HIJACKED
    assert {"agent_class", "trust_score", "p_fraud", "expected_cost_inr", "reason_codes", "latency_ms"} <= set(body)


def test_score_wrapped_payload():
    r = client.post("/score", json={"events": load_events(LEGIT_LLM)})
    assert r.status_code == 200
    assert r.json()["action"] == "allow"


def test_bad_payload_is_rejected():
    assert client.post("/score", json={"events": "nope"}).status_code == 422
    assert client.post("/score", json=[1, 2, 3]).status_code == 422


def test_unknown_session_404():
    assert client.get("/api/score/s-doesnotexist").status_code == 404
    assert client.get("/api/score/..%5Csecrets").status_code == 404


def test_dashboard_served():
    r = client.get("/")
    assert r.status_code == 200
    assert "<html" in r.text.lower()
