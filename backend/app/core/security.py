"""Cryptographic token, password, scope, and Authorization-header security helpers.

Security notes:
- Bearer tokens use `secrets.token_urlsafe(32)` (~256 bits of CSPRNG entropy).
- Persists only lowercase SHA-256 hex digests (matching `CHAR(64)` CHECK constraints).
- Uses constant-time `hmac.compare_digest` for hash comparison.
- Passwords use Argon2id via `pwdlib[argon2]` (never plaintext, never logged).
- Unified strict `Authorization` header parser rejects duplicates and malformed values.
- Never log plaintext tokens, passwords, or Authorization headers.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Sequence
from datetime import timedelta

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

API_TOKEN_TTL = timedelta(hours=24)
EVAL_TOKEN_TTL = timedelta(hours=24)
MCP_TOKEN_TTL = timedelta(days=7)
EPHEMERAL_MCP_TOKEN_TTL = timedelta(minutes=2)

# Explicit least-privilege token scope sets (Phase 8.4.2).
ALLOWED_TOKEN_SCOPES: frozenset[str] = frozenset({"api", "eval", "mcp"})
REST_CUSTOMER_SCOPES: frozenset[str] = frozenset({"api"})
REST_COMMERCE_SCOPES: frozenset[str] = frozenset({"api", "eval"})
EVAL_ONLY_SCOPES: frozenset[str] = frozenset({"eval"})
REVOKE_SELF_SCOPES: frozenset[str] = frozenset({"api", "eval", "mcp"})
MCP_ENDPOINT_SCOPES: frozenset[str] = frozenset({"mcp", "eval"})

# Password length boundaries:
# - Minimum 8 characters avoids trivial dictionary guesses without onerous composition rules.
# - Maximum 128 characters mitigates Argon2id CPU/memory exhaustion on oversized inputs.
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

_password_hasher = PasswordHash((Argon2Hasher(),))
# Precomputed Argon2id hash used during unknown-email login attempts to equalize work.
_DUMMY_PASSWORD_HASH: str = _password_hasher.hash("twiggy-genie-timing-equalizer-value")


def generate_opaque_token() -> str:
    """Generate an unpredictable URL-safe opaque bearer token."""
    return secrets.token_urlsafe(32)


def hash_token(plaintext_token: str) -> str:
    """Return the lowercase SHA-256 hex digest (64 chars) of `plaintext_token`."""
    return hashlib.sha256(plaintext_token.encode("utf-8")).hexdigest()


def verify_token_hash(plaintext_token: str, stored_hash: str) -> bool:
    """Constant-time verification of a candidate bearer token against a stored SHA-256 hash."""
    candidate = hash_token(plaintext_token)
    return hmac.compare_digest(candidate, stored_hash.strip())


def hash_password(plaintext_password: str) -> str:
    """Validate bounds and hash `plaintext_password` using Argon2id."""
    if not isinstance(plaintext_password, str):
        raise ValueError("Password must be a string.")
    if "\x00" in plaintext_password:
        raise ValueError("Password must not contain null characters.")
    if len(plaintext_password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(plaintext_password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must not exceed {MAX_PASSWORD_LENGTH} characters.")
    if not plaintext_password.strip():
        raise ValueError("Password must not be blank.")
    return _password_hasher.hash(plaintext_password)


def verify_password(plaintext_password: str, stored_hash: str | None) -> bool:
    """Safely verify a candidate password against an Argon2id hash (never raises)."""
    if (
        not isinstance(plaintext_password, str)
        or not plaintext_password
        or "\x00" in plaintext_password
        or len(plaintext_password) > MAX_PASSWORD_LENGTH
    ):
        return False
    target_hash = (
        stored_hash
        if isinstance(stored_hash, str) and stored_hash.strip()
        else _DUMMY_PASSWORD_HASH
    )
    try:
        matched = _password_hasher.verify(plaintext_password, target_hash)
    except Exception:
        return False
    # Never report True when comparing against the dummy timing-equalizer hash.
    if target_hash is _DUMMY_PASSWORD_HASH:
        return False
    return bool(matched)


def parse_authorization_headers(
    header_values: Sequence[str | bytes],
) -> tuple[str | None, bool]:
    """Strictly parse raw `Authorization` header values shared by REST and MCP.

    Returns `(bearer_token, has_header)`. Raises `ValueError` on duplicate,
    empty, non-Bearer, or malformed headers without echoing credential values.
    """
    if not header_values:
        return None, False
    if len(header_values) > 1:
        raise ValueError("Duplicate Authorization headers.")

    raw_entry = header_values[0]
    if isinstance(raw_entry, bytes):
        try:
            raw_header = raw_entry.decode("latin-1").strip()
        except UnicodeDecodeError as exc:
            raise ValueError("Malformed Authorization header.") from exc
    elif isinstance(raw_entry, str):
        raw_header = raw_entry.strip()
    else:
        raise ValueError("Malformed Authorization header.")

    if not raw_header:
        raise ValueError("Empty Authorization header.")

    parts = raw_header.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise ValueError("Malformed Authorization header.")

    token = parts[1]
    if not token or any(ord(ch) <= 32 or ord(ch) == 127 for ch in token):
        raise ValueError("Malformed Authorization header.")

    return token, True
