"""Application security primitives: password/PIN hashing, RBAC, and auth tokens.

Stdlib-only (hashlib / hmac / json / secrets / threading). Passwords and PINs
are never stored in plaintext.

Password/PIN format:  pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>
Auth token format:    <user_id>:<role>:<expiry_unix>:<jti>.<hmac_sha256_hex>
                      (legacy 3-field tokens without jti remain verifiable)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Optional, Tuple

from app_core.config import Config
from app_core.utils import atomic_save, ensure_dir

_PBKDF2_ITERATIONS = 200_000
_AUTH_TOKEN_TTL_SECONDS = 8 * 60 * 60  # 8 hour admin session

# ── RBAC role hierarchy ─────────────────────────────────────────────────────
# Canonical roles (Master Architecture §11.1):
#   owner, admin (administrator), creative_operator, staff (+ legacy operator)

OWNER_ROLES: frozenset[str] = frozenset({"owner"})
ADMIN_ROLES: frozenset[str] = frozenset({"owner", "admin", "administrator"})
CREATIVE_ROLES: frozenset[str] = frozenset(
    {"owner", "admin", "administrator", "creative_operator"}
)
OPERATOR_ROLES: frozenset[str] = frozenset(
    {"owner", "admin", "administrator", "creative_operator", "staff", "operator"}
)

CANONICAL_ROLE_DEFS: tuple[tuple[str, str, bool], ...] = (
    ("owner", "Owner — full system and security control", True),
    ("admin", "Administrator — full booth management", True),
    ("creative_operator", "Creative Operator — frames, filters, layouts & booth ops", False),
    ("staff", "Staff — assisted kiosk operations and read access", False),
    ("operator", "Operator — legacy alias for Staff read/run access", False),
)


def role_has_access(role: Optional[str], allowed: frozenset[str]) -> bool:
    return bool(role and role.strip().lower() in allowed)


# ── password / PIN hashing ──────────────────────────────────────────────────

def hash_password(password: str, *, iterations: int = _PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    if not stored:
        return False
    try:
        algo, iterations_s, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iterations_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, AttributeError):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(dk, expected)


# A PIN is hashed exactly like a password (it is a secret too).
hash_pin = hash_password
verify_pin = verify_password


def verify_operator_pin(pin: str) -> bool:
    """Verify a staff/operator kiosk PIN (for assisted unlock & operator menu).

    Resolution order:
      1. ``OPERATOR_UNLOCK_PIN`` environment variable (plaintext or ``pbkdf2_sha256$...``)
      2. ``security.operator_pin`` in config.json (plaintext or ``pbkdf2_sha256$...``)
      3. Default kiosk setup PIN ``"123456"``
    """
    candidate = (pin or "").strip()
    if not candidate:
        return False
    import os
    expected = (
        os.environ.get("OPERATOR_UNLOCK_PIN")
        or Config.instance().get("security.operator_pin")
        or "123456"
    )
    expected_str = str(expected).strip()
    if expected_str.startswith("pbkdf2_sha256$"):
        return verify_pin(candidate, expected_str)
    return hmac.compare_digest(candidate.encode("utf-8"), expected_str.encode("utf-8"))


# ── auth tokens & revocation ────────────────────────────────────────────────

_revoke_lock = threading.Lock()
_revoked_cache: dict[str, int] = {}  # token_id -> expiry_unix
_revoked_cache_path: Optional[Path] = None


def _auth_secret() -> bytes:
    key_dir = Path(Config.instance().data_dir)
    ensure_dir(key_dir)
    key_path = key_dir / "auth_secret.key"
    if key_path.exists():
        return key_path.read_bytes()
    key = secrets.token_bytes(32)
    key_path.write_bytes(key)
    return key


def _revocation_store_path() -> Path:
    key_dir = Path(Config.instance().data_dir)
    ensure_dir(key_dir)
    return key_dir / "revoked_tokens.json"


def _load_revoked_locked() -> dict[str, int]:
    global _revoked_cache, _revoked_cache_path
    store_path = _revocation_store_path()
    if _revoked_cache_path != store_path:
        _revoked_cache_path = store_path
        _revoked_cache = {}
        if store_path.exists():
            try:
                raw = json.loads(store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    _revoked_cache = {
                        str(k): int(v) for k, v in raw.items()
                    }
            except Exception:
                _revoked_cache = {}
    now = int(time.time())
    expired = [k for k, exp in _revoked_cache.items() if exp < now]
    for k in expired:
        _revoked_cache.pop(k, None)
    return _revoked_cache


def _persist_revoked_locked(data: dict[str, int]) -> None:
    store_path = _revocation_store_path()
    atomic_save(store_path, json.dumps(data, sort_keys=True).encode("utf-8"))


def _token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]


def _parse_token_parts(token: str) -> Optional[Tuple[int, str, int, Optional[str], str]]:
    try:
        payload, sig = token.rsplit(".", 1)
        parts = payload.split(":")
        if len(parts) == 3:
            user_id_s, role, expiry_s = parts
            jti: Optional[str] = None
        elif len(parts) == 4:
            user_id_s, role, expiry_s, jti = parts
        else:
            return None
        return int(user_id_s), role, int(expiry_s), jti, sig
    except (ValueError, AttributeError):
        return None


def issue_auth_token(
    user_id: int,
    role: str,
    ttl_seconds: int = _AUTH_TOKEN_TTL_SECONDS,
) -> str:
    expiry = int(time.time()) + max(1, ttl_seconds)
    jti = secrets.token_hex(12)
    msg = f"{user_id}:{role}:{expiry}:{jti}".encode("utf-8")
    sig = hmac.new(_auth_secret(), msg, hashlib.sha256).hexdigest()
    return f"{user_id}:{role}:{expiry}:{jti}.{sig}"


def revoke_auth_token(token: Optional[str]) -> bool:
    """Revoke a bearer token immediately (persisted across restarts)."""
    if not token:
        return False
    parsed = _parse_token_parts(token)
    if parsed is None:
        return False
    _uid, _role, expiry, jti, _sig = parsed
    key = jti or _token_fingerprint(token)
    with _revoke_lock:
        data = _load_revoked_locked()
        data[key] = max(expiry, int(time.time()) + 60)
        _persist_revoked_locked(data)
    return True


def is_token_revoked(token: Optional[str]) -> bool:
    if not token:
        return False
    parsed = _parse_token_parts(token)
    if parsed is None:
        return False
    _uid, _role, _expiry, jti, _sig = parsed
    key = jti or _token_fingerprint(token)
    with _revoke_lock:
        data = _load_revoked_locked()
        return key in data


def clear_revoked_tokens() -> None:
    """Clear token revocation store (for isolated test suites)."""
    with _revoke_lock:
        _revoked_cache.clear()
        store_path = _revocation_store_path()
        if store_path.exists():
            store_path.unlink(missing_ok=True)


def verify_auth_token(token: Optional[str]) -> Optional[Tuple[int, str]]:
    """Return (user_id, role) if valid, unexpired, and not revoked; else None."""
    if not token:
        return None
    parsed = _parse_token_parts(token)
    if parsed is None:
        return None
    user_id, role, expiry, jti, sig = parsed
    if time.time() > expiry:
        return None
    payload = (
        f"{user_id}:{role}:{expiry}:{jti}"
        if jti is not None
        else f"{user_id}:{role}:{expiry}"
    )
    expected = hmac.new(
        _auth_secret(), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    if is_token_revoked(token):
        return None
    return user_id, role
