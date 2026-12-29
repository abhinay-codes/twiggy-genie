"""Defense-in-depth log redaction and transport logger hardening.

Prevents third-party SDK debug loggers (notably `mcp.client.streamable_http`
and `httpcore2.http11`) from emitting raw SSE payloads, HTTP wire chunks,
checkout confirmation tokens, bearer tokens, or Authorization headers even
when application-wide `DEBUG` logging is enabled.

Does NOT modify installed third-party package source code.
"""

from __future__ import annotations

import logging
import re

# Transport loggers whose DEBUG output can contain raw HTTP bodies/headers/SSE frames.
SENSITIVE_TRANSPORT_LOGGERS: tuple[str, ...] = (
    "mcp.client.streamable_http",
    "mcp.client.session",
    "mcp.server.streamable_http",
    "sse_starlette",
    "sse_starlette.sse",
    "httpcore",
    "httpcore2",
    "httpcore2.http11",
    "httpcore2.connection",
    "httpx",
    "httpx2",
)

# Loggers clamped to at least INFO unless already stricter (keeps INFO/WARN/ERROR diagnostics).
RAW_PAYLOAD_DEBUG_LOGGERS: tuple[str, ...] = (
    "mcp.client.streamable_http",
    "mcp.server.streamable_http",
    "sse_starlette",
    "sse_starlette.sse",
    "httpcore",
    "httpcore2",
    "httpcore2.http11",
    "httpcore2.connection",
    "httpx",
    "httpx2",
)

_REDACTED = "[REDACTED]"

# Full-payload replacements for known raw wire/SSE debug messages.
_RAW_FRAME_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^SSE message:.*", re.DOTALL), "SSE message: [REDACTED_MCP_PAYLOAD]"),
    (
        re.compile(r"^Sending client message:.*", re.DOTALL),
        "Sending client message: [REDACTED_MCP_PAYLOAD]",
    ),
    (re.compile(r"^chunk:\s*b?['\"].*", re.DOTALL), "chunk: [REDACTED_HTTP_CHUNK]"),
)

# Targeted value redactions catching plain, escaped-JSON, and bytes-repr formats.
_SECRET_VALUE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization: Bearer <token> (plain text or bytes tuple repr)
    (
        re.compile(r"(?i)(bearer\s+)[^\s'\",;\]}]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)(b?['\"]authorization['\"][\s,:]+b?['\"])([^'\"]+)(['\"])"
        ),
        r"\1[REDACTED]\3",
    ),
    # Cookie / Set-Cookie headers (plain text or bytes tuple repr)
    (
        re.compile(
            r"(?i)(b?['\"](?:set-)?cookie['\"][\s,:]+b?['\"])([^'\"]+)(['\"])"
        ),
        r"\1[REDACTED]\3",
    ),
    (
        re.compile(r"(?i)((?:set-)?cookie\s*:\s*)([^\r\n]+)"),
        r"\1[REDACTED]",
    ),
    # Gemini / API key headers (plain text or bytes tuple repr)
    (
        re.compile(
            r"(?i)(b?['\"]x-(?:goog-)?api-key['\"][\s,:]+b?['\"])([^'\"]+)(['\"])"
        ),
        r"\1[REDACTED]\3",
    ),
    (
        re.compile(r"(?i)(x-(?:goog-)?api-key\s*:\s*)([^\s'\",;\]}]+)"),
        r"\1[REDACTED]",
    ),
    # Sensitive JSON/dict keys (plain `"key": "val"` and escaped `\"key\": \"val\"`)
    (
        re.compile(
            r"(?i)(\\*['\"]?(?:confirmation_token|high_value_confirmation_token|"
            r"access_token|bearer_token|token|gemini_api_key|agent_secret_encryption_key|"
            r"api_key|client_secret|secret|dsn|database_url|redis_url|rate_limit_redis_url|"
            r"password|password_hash|token_hash)\\*['\"]?\s*[:=]\s*)"
            r"(\\*['\"])([^'\"\\]+)(\\*['\"])"
        ),
        r"\1\2[REDACTED]\4",
    ),
    # Unquoted sensitive key=value / key: value pairs
    (
        re.compile(
            r"(?i)(\b(?:confirmation_token|high_value_confirmation_token|"
            r"access_token|bearer_token|token|gemini_api_key|agent_secret_encryption_key|"
            r"api_key|client_secret|secret|dsn|database_url|redis_url|rate_limit_redis_url|"
            r"password|password_hash|token_hash)\s*[:=]\s*)([^\s'\",;\]}]+)"
        ),
        r"\1[REDACTED]",
    ),
    # High-value HMAC token signature format (`hv_<64-hex>`).
    (re.compile(r"\bhv_[0-9a-fA-F]{32,}\b"), _REDACTED),
    # Fernet ciphertext prefix (`gAAAAAB...`).
    (re.compile(r"\bgAAAAAB[A-Za-z0-9_-]{40,}={0,2}\b"), _REDACTED),
    # Embedded credentials inside database/Redis URLs (`scheme://user:pass@host`).
    (
        re.compile(r"(?i)((?:rediss?|postgres(?:ql)?(?:\+[a-z0-9_]+)?)://[^:\s/@]*:)([^@\s]+)(@)"),
        r"\1[REDACTED]\3",
    ),
    # Email addresses (PII redaction in logs and tracebacks).
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
)


def redact_sensitive_log_text(text: str) -> str:
    """Return `text` with raw MCP/HTTP payloads and known secret values redacted."""
    if not text:
        return text

    for pattern, replacement in _RAW_FRAME_PATTERNS:
        if pattern.match(text):
            return pattern.sub(replacement, text)

    redacted = text
    for pattern, replacement in _SECRET_VALUE_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


class SecretRedactionFilter(logging.Filter):
    """Logging filter that redacts sensitive MCP payloads and credentials in place."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            return True

        redacted = redact_sensitive_log_text(rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()

        if record.exc_text:
            safe_exc = redact_sensitive_log_text(record.exc_text)
            if safe_exc != record.exc_text:
                record.exc_text = safe_exc
        return True


def _ensure_filter(target: logging.Filterer) -> None:
    if not any(isinstance(f, SecretRedactionFilter) for f in target.filters):
        target.addFilter(SecretRedactionFilter())


def install_secret_log_protection(*, clamp_transport_debug: bool = True) -> None:
    """Idempotently install redaction filters and optional INFO clamps on transport loggers."""
    root = logging.getLogger()
    _ensure_filter(root)
    for handler in root.handlers:
        _ensure_filter(handler)

    for logger_name in SENSITIVE_TRANSPORT_LOGGERS:
        target = logging.getLogger(logger_name)
        _ensure_filter(target)
        for handler in target.handlers:
            _ensure_filter(handler)

    if clamp_transport_debug:
        for logger_name in RAW_PAYLOAD_DEBUG_LOGGERS:
            transport_logger = logging.getLogger(logger_name)
            if transport_logger.level == logging.NOTSET or transport_logger.level < logging.INFO:
                transport_logger.setLevel(logging.INFO)
