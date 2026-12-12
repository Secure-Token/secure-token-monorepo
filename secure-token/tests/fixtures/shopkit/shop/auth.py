"""Signed session tokens: base64url(payload).base64url(hmac-sha256)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time


class InvalidToken(Exception):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(payload: dict, secret: bytes, ttl_seconds: int = 3600, now: float | None = None) -> str:
    body = dict(payload, exp=int((now or time.time()) + ttl_seconds))
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    mac = hmac.new(secret, raw, hashlib.sha256).digest()
    return f"{_b64(raw)}.{_b64(mac)}"


def verify(token: str, secret: bytes, now: float | None = None) -> dict:
    try:
        raw_b64, mac_b64 = token.split(".")
        raw, mac = _unb64(raw_b64), _unb64(mac_b64)
    except ValueError as error:
        raise InvalidToken("malformed token") from error
    expected = hmac.new(secret, raw, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise InvalidToken("bad signature")
    body = json.loads(raw)
    if body.get("exp", 0) < (now or time.time()):
        raise InvalidToken("expired")
    return body


def has_role(claims: dict, role: str) -> bool:
    return role in claims.get("roles", [])
