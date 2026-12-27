"""Cryptographic token helpers for opaque bearer authentication.

Security notes:
- Uses `secrets.token_urlsafe(32)` (~256 bits of CSPRNG entropy).
- Persists only lowercase SHA-256 hex digests (matching `CHAR(64)` CHECK constraints).
- Uses constant-time `hmac.compare_digest` for hash comparison.
- Never log plaintext tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

EVAL_TOKEN_TTL = timedelta(hours=24)
MCP_TOKEN_TTL = timedelta(days=7)  # Reserved for future MCP phase; never used for eval tokens.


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
