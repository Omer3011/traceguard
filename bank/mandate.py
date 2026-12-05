"""Signed agent mandates (AP2-inspired).

A mandate is what a customer (the principal) delegates to an agent: who the
agent is, how much it may spend, where, how often and until when. The customer's
key signs it; the bank verifies it with the customer's registered public key.

Token format (compact, header-safe):
    v1.<base64url(JSON payload)>.<base64url(Ed25519 signature over the payload bytes)>

Payload fields: principal, agent_id, task, max_amount, merchants, payees,
frequency ("once" | "daily" | "any"), issued_ms, expires_ms.

The keys here are synthetic test keys generated on first use under data/keys/
(git-ignored). In a real deployment the principal's private key lives in the
customer's wallet or banking app, never on the bank's server.
"""

from __future__ import annotations

import base64
import json
import threading
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

KEY_DIR = Path(__file__).resolve().parent.parent / "data" / "keys"
# Public half of each principal's key, committed to the repo (private keys stay git-ignored).
PUBLIC_REGISTRY = Path(__file__).resolve().parent.parent / "data" / "public_keys.json"
_lock = threading.Lock()
_pub_cache: dict[str, Ed25519PublicKey] = {}


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _key_path(principal: str) -> Path:
    return KEY_DIR / f"{principal}.ed25519.pem"


def private_key(principal: str) -> Ed25519PrivateKey:
    """The principal's signing key (created on first use; test keys only)."""
    with _lock:
        KEY_DIR.mkdir(parents=True, exist_ok=True)
        p = _key_path(principal)
        if not p.exists():
            k = Ed25519PrivateKey.generate()
            p.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        key = serialization.load_pem_private_key(p.read_bytes(), password=None)
        _register(principal, key)  # no-op when already registered
        return key


def _registry() -> dict[str, str]:
    try:
        return json.loads(PUBLIC_REGISTRY.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _keys_of(reg: dict, principal: str) -> list[str]:
    v = reg.get(principal) or []
    return [v] if isinstance(v, str) else list(v)


def _register(principal: str, key: Ed25519PrivateKey) -> None:
    """Publish the principal's public key to the committed registry (the bank's view of customer keys).
    A principal may hold several keys (rotation, or a fresh clone generating its own test keys);
    old keys stay valid so previously recorded mandates still verify."""
    reg = _registry()
    raw = _b64e(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    keys = _keys_of(reg, principal)
    if raw not in keys:
        reg[principal] = keys + [raw]
        PUBLIC_REGISTRY.parent.mkdir(parents=True, exist_ok=True)
        PUBLIC_REGISTRY.write_text(json.dumps(reg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _pub_cache.pop(principal, None)


def public_keys(principal: str) -> list[Ed25519PublicKey]:
    """The bank only needs public keys: read them from the registry, so a clone without
    the private test keys can still verify recorded mandates."""
    if principal not in _pub_cache:
        keys = [Ed25519PublicKey.from_public_bytes(_b64d(k)) for k in _keys_of(_registry(), principal)]
        if not keys and _key_path(principal).exists():
            keys = [serialization.load_pem_private_key(_key_path(principal).read_bytes(), password=None).public_key()]
        _pub_cache[principal] = keys
    return _pub_cache[principal]


def sign(payload: dict, signer: str | None = None) -> str:
    """Sign a mandate payload with the principal's key (or `signer`'s, to simulate a forgery)."""
    body = json.dumps({k: v for k, v in payload.items() if k != "sig"}, separators=(",", ":"), sort_keys=True).encode()
    sig = private_key(signer or payload["principal"]).sign(body)
    return f"v1.{_b64e(body)}.{_b64e(sig)}"


def tamper(token: str, **changes) -> str:
    """Edit a signed mandate's payload but keep the old signature (a forged scope)."""
    _, body, sig = token.split(".")
    payload = json.loads(_b64d(body))
    payload.update(changes)
    return f"v1.{_b64e(json.dumps(payload, separators=(',', ':'), sort_keys=True).encode())}.{sig}"


def verify(token: str | None) -> dict:
    """Parse and verify a mandate token. Never raises.

    Returns {present, format, sig_valid, payload, error}. `format` is "v1" for
    signed tokens and "legacy" for the older unsigned base64-JSON form, which is
    accepted for parsing but never counts as signed.
    """
    out = {"present": bool(token), "format": None, "sig_valid": False, "payload": None, "error": None}
    if not token:
        return out
    try:
        if token.startswith("v1."):
            _, body, sig = token.split(".")
            raw = _b64d(body)
            out.update(format="v1", payload=json.loads(raw))
            pubs = public_keys(out["payload"].get("principal", ""))
            if not pubs:
                out["error"] = "unknown_principal_key"
                return out
            for pub in pubs:
                try:
                    pub.verify(_b64d(sig), raw)
                    out["sig_valid"] = True
                    break
                except InvalidSignature:
                    continue
            else:
                raise InvalidSignature
        else:
            out.update(format="legacy", payload=json.loads(_b64d(token)), error="unsigned")
    except InvalidSignature:
        out["error"] = "bad_signature"
    except Exception as exc:  # malformed token
        out["error"] = f"malformed:{type(exc).__name__}"
    return out
