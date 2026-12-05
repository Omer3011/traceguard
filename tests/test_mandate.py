import pytest

from bank import mandate


@pytest.fixture(autouse=True)
def isolated_keys(tmp_path, monkeypatch):
    """Fresh key directory and public registry per test, so tests never touch data/."""
    monkeypatch.setattr(mandate, "KEY_DIR", tmp_path / "keys")
    monkeypatch.setattr(mandate, "PUBLIC_REGISTRY", tmp_path / "public_keys.json")
    monkeypatch.setattr(mandate, "_pub_cache", {})


def payload(**over):
    p = {"principal": "asha", "agent_id": "agent/1", "task": "pay bill", "max_amount": 3000,
         "merchants": ["m-power"], "payees": [], "frequency": "once", "issued_ms": 1, "expires_ms": 2}
    p.update(over)
    return p


def test_sign_and_verify_roundtrip():
    out = mandate.verify(mandate.sign(payload()))
    assert out["sig_valid"] is True
    assert out["error"] is None
    assert out["payload"]["max_amount"] == 3000


def test_verification_needs_only_the_public_registry(tmp_path):
    token = mandate.sign(payload())
    for f in (tmp_path / "keys").iterdir():  # throw the private keys away
        f.unlink()
    mandate._pub_cache.clear()
    assert mandate.verify(token)["sig_valid"] is True


def test_rotated_keys_both_verify(tmp_path):
    old = mandate.sign(payload())
    for f in (tmp_path / "keys").iterdir():  # lose the private key: a fresh one gets generated
        f.unlink()
    new = mandate.sign(payload())
    assert mandate.verify(old)["sig_valid"] and mandate.verify(new)["sig_valid"]
    assert len(mandate.public_keys("asha")) == 2


def test_tampered_scope_fails():
    token = mandate.tamper(mandate.sign(payload()), max_amount=900000)
    out = mandate.verify(token)
    assert out["sig_valid"] is False
    assert out["error"] == "bad_signature"
    assert out["payload"]["max_amount"] == 900000


def test_signed_by_someone_else_fails():
    mandate.private_key("asha")  # asha's key is registered
    out = mandate.verify(mandate.sign(payload(), signer="mallory"))
    assert out == {**out, "sig_valid": False, "error": "bad_signature"}


def test_unknown_principal():
    token = mandate.sign(payload(principal="ghost"))
    (mandate.PUBLIC_REGISTRY).write_text("{}", encoding="utf-8")
    for f in (mandate.KEY_DIR).iterdir():
        f.unlink()
    mandate._pub_cache.clear()
    assert mandate.verify(token)["error"] == "unknown_principal_key"


@pytest.mark.parametrize("token,error", [(None, None), ("v1.garbage", "malformed:ValueError"), ("v1.a.b", "malformed:UnicodeDecodeError")])
def test_malformed_tokens_never_raise(token, error):
    out = mandate.verify(token)
    assert out["sig_valid"] is False
    if error:
        assert out["error"].startswith("malformed")
