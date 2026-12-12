"""Security primitives shared by Core identity and the simulated Pool.

Spec references: child 02 (Argon2id, opaque sessions, CSRF, TOTP), child 16 §A/§E
(canonical JSON, SHA-256, Ed25519 detached signatures, key IDs).
Nothing in this module logs secrets, raw tokens or private keys.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

# Child 02: Argon2id minimum memory=64 MiB, iterations=3, parallelism=1.
PASSWORD_HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1, hash_len=32, salt_len=16)
CANONICAL_JSON_VERSION = "ST-CJSON-1"


def utcnow() -> datetime:
    return datetime.now(UTC)


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def new_token(num_bytes: int = 32) -> str:
    """Opaque URL-safe random token; 32 bytes = 256 bits."""
    return secrets.token_urlsafe(num_bytes)


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    return PASSWORD_HASHER.hash(password)


def verify_password(encoded_hash: str, password: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(encoded_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(encoded_hash: str) -> bool:
    return PASSWORD_HASHER.check_needs_rehash(encoded_hash)


# A local denylist of common/breached passwords (child 02: reject known common passwords).
COMMON_PASSWORDS = frozenset(
    {
        "password1234", "123456789012", "qwertyuiopas", "iloveyou1234", "passwordpassword",
        "letmein12345", "welcome12345", "administrator", "changeme1234", "secure_token",
        "1234567890123", "aaaaaaaaaaaa", "football1234", "monkey123456", "dragon123456",
        "trustno11234", "baseball1234", "sunshine1234", "princess1234", "password12345",
    }
)


def password_policy_violation(password: str) -> str | None:
    """Child 02: 12–128 chars, passphrases allowed, no composition rules, local denylist."""
    if len(password) < 12:
        return "PASSWORD_TOO_SHORT"
    if len(password) > 128:
        return "PASSWORD_TOO_LONG"
    if password.strip().lower() in COMMON_PASSWORDS or len(set(password)) < 4:
        return "PASSWORD_TOO_COMMON"
    return None


# ---------------------------------------------------------------- data key
def _key_dir() -> Path:
    root = Path(os.getenv("ST_KEY_DIR", Path(__file__).resolve().parents[2] / "data" / "keys"))
    root.mkdir(parents=True, exist_ok=True)
    return root


def _data_key() -> bytes:
    """Fernet key for at-rest secrets (TOTP seeds). Env var wins; else a local key file."""
    env_key = (os.getenv("ST_DATA_ENCRYPTION_KEY") or "").strip()
    if env_key:
        try:
            Fernet(env_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise RuntimeError("ST_DATA_ENCRYPTION_KEY is not a Fernet key (32 url-safe base64 bytes); leave it empty "
                               "to use a generated local key file") from exc
        return env_key.encode("ascii")
    path = _key_dir() / "data-encryption.key"
    if not path.exists():
        path.write_bytes(Fernet.generate_key())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path.read_bytes().strip()


def encrypt_secret(value: str) -> str:
    return Fernet(_data_key()).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str | None:
    try:
        return Fernet(_data_key()).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


# ---------------------------------------------------------------- TOTP (RFC 6238)
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _hotp(secret_b32: str, counter: int, digits: int = 6) -> str:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def totp_code(secret_b32: str, at: float | None = None, step: int = 30) -> str:
    return _hotp(secret_b32, int((at if at is not None else time.time()) // step))


def verify_totp(secret_b32: str, code: str | None, at: float | None = None, window: int = 1) -> bool:
    if not code or not code.isdigit():
        return False
    now = at if at is not None else time.time()
    return any(
        constant_time_equals(_hotp(secret_b32, int(now // 30) + drift), code)
        for drift in range(-window, window + 1)
    )


def totp_provisioning_uri(secret_b32: str, account: str, issuer: str = "Secure Token") -> str:
    from urllib.parse import quote

    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret_b32}&issuer={quote(issuer)}"


# ---------------------------------------------------------------- canonical JSON
def _canonical_default(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("naive datetime cannot be canonicalized")
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"type {type(value).__name__} is not canonical-JSON serializable")


def canonical_json(value) -> bytes:
    """Versioned canonical serialization: sorted keys, no whitespace, UTF-8, no floats."""
    _reject_floats(value)
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_canonical_default
    ).encode("utf-8")


def _reject_floats(value) -> None:
    if isinstance(value, float):
        raise ValueError("binary floats are not permitted in canonical payloads; use Decimal strings")
    if isinstance(value, dict):
        for item in value.values():
            _reject_floats(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_floats(item)


def canonical_hash(value) -> str:
    return sha256_hex(canonical_json(value))


# ---------------------------------------------------------------- Ed25519
def generate_ed25519() -> tuple[bytes, str]:
    """Return (private PEM bytes, public key base64 raw)."""
    private = Ed25519PrivateKey.generate()
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public_raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return pem, base64.b64encode(public_raw).decode("ascii")


def store_private_key(key_id: str, pem: bytes) -> Path:
    """Private keys live only in the key directory (never DB plaintext, logs or browser)."""
    safe = "".join(ch for ch in key_id if ch.isalnum() or ch in "-_")
    if safe != key_id:
        raise ValueError("invalid key id")
    path = _key_dir() / f"{safe}.ed25519.pem"
    path.write_bytes(pem)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def load_private_key(key_id: str) -> Ed25519PrivateKey:
    safe = "".join(ch for ch in key_id if ch.isalnum() or ch in "-_")
    path = _key_dir() / f"{safe}.ed25519.pem"
    if safe != key_id or not path.exists():
        raise KeyError("signing key unavailable")
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise KeyError("signing key has wrong type")
    return key


def sign_detached(key_id: str, message: bytes) -> str:
    return base64.b64encode(load_private_key(key_id).sign(message)).decode("ascii")


def verify_detached(public_key_b64: str, message: bytes, signature_b64: str) -> bool:
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
        public.verify(base64.b64decode(signature_b64), message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False
