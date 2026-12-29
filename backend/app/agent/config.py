"""Agent runtime configuration derived from centralized `app.core.config.Settings`.

Never logs, prints, or persists `gemini_api_key` or `agent_secret_encryption_key`.
Gemini clients are NOT instantiated here (deferred to Phase 6.4).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import SecretStr

from app.core.config import Settings, get_settings

_PG_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class AgentRuntimeConfig:
    """Immutable view of agent-specific settings."""

    gemini_api_key: SecretStr | None
    gemini_model: str
    mcp_server_url: str
    llm_timeout_seconds: float
    conversation_ttl_seconds: int
    pending_preview_ttl_seconds: int
    checkpoint_schema: str
    secret_encryption_key: SecretStr | None
    database_url: str
    turn_timeout_seconds: float = 45.0

    def __post_init__(self) -> None:
        if (
            isinstance(self.turn_timeout_seconds, bool)
            or self.turn_timeout_seconds <= 0
            or self.turn_timeout_seconds > 300.0
        ):
            raise ValueError("turn_timeout_seconds must be in (0, 300.0].")


def validate_schema_name(schema_name: str) -> str:
    """Validate a PostgreSQL schema identifier strictly before use in SQL/search_path."""
    cleaned = schema_name.strip()
    if not _PG_IDENTIFIER_RE.match(cleaned) or len(cleaned) > 63:
        raise ValueError(
            "Invalid checkpoint schema name; must match ^[a-z_][a-z0-9_]*$ (<=63 chars)."
        )
    return cleaned


def to_psycopg_dsn(database_url: str) -> str:
    """Convert a SQLAlchemy PostgreSQL URL (`postgresql+psycopg://...`) to a libpq DSN."""
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    if database_url.startswith("postgresql://") or database_url.startswith("postgres://"):
        return database_url
    raise ValueError(
        "Unsupported DATABASE_URL scheme for LangGraph PostgresSaver; expected PostgreSQL."
    )


def get_agent_config(settings: Settings | None = None) -> AgentRuntimeConfig:
    """Build an immutable `AgentRuntimeConfig` from `Settings`."""
    cfg = settings if settings is not None else get_settings()
    return AgentRuntimeConfig(
        gemini_api_key=cfg.gemini_api_key,
        gemini_model=cfg.gemini_model,
        mcp_server_url=cfg.mcp_server_url,
        llm_timeout_seconds=cfg.agent_llm_timeout_seconds,
        turn_timeout_seconds=cfg.agent_turn_timeout_seconds,
        conversation_ttl_seconds=cfg.agent_conversation_ttl_seconds,
        pending_preview_ttl_seconds=cfg.agent_pending_preview_ttl_seconds,
        checkpoint_schema=validate_schema_name(cfg.agent_checkpoint_schema),
        secret_encryption_key=cfg.agent_secret_encryption_key,
        database_url=cfg.database_url,
    )
