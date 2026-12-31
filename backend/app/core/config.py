"""Centralized application configuration powered by pydantic-settings."""

import json
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = BACKEND_DIR / ".env"
_PG_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
DEFAULT_MCP_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1:*", "localhost:*", "[::1]:*")
DEFAULT_MCP_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
)
_PLACEHOLDER_SECRET_MARKERS: tuple[str, ...] = (
    "replace_with",
    "replace-with",
    "placeholder",
    "changeme",
    "change-me",
    "change_me",
    "your-secret",
    "your_secret",
    "example-secret",
    "example_secret",
    "insert-secret",
    "insert_secret",
)


def _is_placeholder_secret(raw: str) -> bool:
    """Return True when a secret value contains an obvious template placeholder marker."""
    lowered = raw.strip().lower()
    return any(marker in lowered for marker in _PLACEHOLDER_SECRET_MARKERS)


def normalize_database_url(database_url: str) -> str:
    """Normalize bare PostgreSQL URLs to explicitly select Psycopg 3 (`postgresql+psycopg://`).

    - Rewrites `postgres://...` and `postgresql://...` to `postgresql+psycopg://...`.
    - Leaves explicit dialects (e.g. `postgresql+psycopg://`, `sqlite://`) intact.
    - Preserves host, port, database, credentials, and query params (e.g. `sslmode=require`).
    """
    cleaned = database_url.strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned.removeprefix("postgres://")
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned.removeprefix("postgresql://")
    return cleaned


def _parse_str_list(value: object) -> list[str]:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError("Expected a JSON array of strings.")
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [part.strip() for part in raw.split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("Expected a comma-separated string or list of strings.")


class Settings(BaseSettings):
    """Application and database settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = Field(default="Twiggy Genie API", min_length=1)
    app_env: Literal["development", "testing", "staging", "production"] = "development"
    debug: bool = False

    # Observability settings (Batch 2 — zero new dependencies)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "text"] = "json"
    metrics_enabled: bool = False

    database_url: str = Field(..., min_length=1)
    test_database_url: str | None = None

    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=200)
    db_pool_timeout: int = Field(default=30, ge=1, le=300)
    db_pool_recycle: int = Field(default=1800, ge=0)
    db_connect_timeout_seconds: int = Field(default=10, ge=1, le=60)
    db_statement_timeout_ms: int = Field(default=30_000, ge=100, le=300_000)
    db_slow_query_threshold_ms: float = Field(default=250.0, gt=0, le=60_000.0)
    db_echo: bool = False
    checkpointer_pool_min_size: int = Field(default=1, ge=1, le=20)
    checkpointer_pool_max_size: int = Field(default=4, ge=1, le=50)
    checkpointer_auto_setup: bool = False

    # Checkout & ETA defaults (MVP recommendations from PHYSICAL_SCHEMA_DESIGN.md Section 14)
    preview_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    high_value_hmac_secret: SecretStr | None = None
    high_value_hmac_previous_secret: SecretStr | None = None
    delivery_fee_inr: str = Field(default="0.00")
    tax_rate: str = Field(default="0.00")
    eta_road_factor: float = Field(default=1.3, gt=0)
    eta_avg_speed_kmh: float = Field(default=20.0, gt=0)
    eta_handoff_minutes: int = Field(default=5, ge=0)
    eta_default_travel_minutes: int = Field(default=15, ge=1)

    # Guarded deterministic order simulator (disabled by default; eval_user only)
    enable_order_simulator: bool = False

    # Legacy/evaluation provisioning gates (fail closed in staging/production unless explicitly enabled)
    enable_eval_token_endpoint: bool = False
    enable_legacy_profile_create: bool = False

    # MCP transport security & scaling configuration (Phase 8.2)
    mcp_allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_MCP_ALLOWED_HOSTS)
    )
    mcp_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_MCP_ALLOWED_ORIGINS)
    )
    mcp_stateless_http: bool = False

    # Edge security configuration (Phase 8.2)
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    cors_allow_credentials: bool = False
    trusted_proxy_hops: int = Field(default=0, ge=0, le=10)
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=50_000_000)
    rate_limit_enabled: bool = True
    rate_limit_backend: Literal["memory", "redis"] = "memory"
    rate_limit_require_distributed: bool = False
    rate_limit_redis_url: SecretStr | None = None
    rate_limit_redis_timeout_seconds: float = Field(default=2.0, gt=0, le=30.0)
    rate_limit_redis_key_prefix: str = Field(
        default="twiggy:rl", min_length=1, max_length=64
    )
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_eval_token_max: int = Field(default=30, ge=1, le=100_000)
    rate_limit_profile_create_max: int = Field(default=30, ge=1, le=100_000)
    rate_limit_auth_max: int = Field(default=60, ge=1, le=100_000)
    rate_limit_chat_max: int = Field(default=60, ge=1, le=100_000)
    rate_limit_order_write_max: int = Field(default=60, ge=1, le=100_000)

    # LangGraph agent & preview secret vault configuration (Phase 6.2 foundation)
    gemini_api_key: SecretStr | None = None
    gemini_model: str = Field(default="gemini-2.5-flash", min_length=1)
    mcp_server_url: str = Field(default="http://127.0.0.1:8000/mcp", min_length=1)
    agent_llm_timeout_seconds: float = Field(default=20.0, gt=0, le=120.0)
    agent_turn_timeout_seconds: float = Field(default=45.0, gt=0, le=300.0)
    agent_conversation_ttl_seconds: int = Field(default=86400, ge=60, le=604800)
    agent_pending_preview_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    agent_checkpoint_schema: str = Field(
        default="langgraph_checkpoints",
        min_length=1,
        max_length=63,
    )
    agent_secret_encryption_key: SecretStr | None = None

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("LOG_LEVEL must be a valid logging level name.")
        return value.strip().upper()

    @field_validator("log_format", mode="before")
    @classmethod
    def normalize_log_format(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("LOG_FORMAT must be 'json' or 'text'.")
        return value.strip().lower()

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("DATABASE_URL must not be empty.")
        return normalize_database_url(cleaned)

    @field_validator("gemini_model")
    @classmethod
    def validate_gemini_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("GEMINI_MODEL must not be empty.")
        return cleaned

    @field_validator("mcp_server_url")
    @classmethod
    def validate_mcp_server_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("MCP_SERVER_URL must be a valid http:// or https:// URL.")
        return cleaned

    @field_validator("agent_checkpoint_schema")
    @classmethod
    def validate_checkpoint_schema(cls, value: str) -> str:
        cleaned = value.strip()
        if not _PG_IDENTIFIER_RE.match(cleaned):
            raise ValueError(
                "AGENT_CHECKPOINT_SCHEMA must be a valid lowercase PostgreSQL identifier "
                "(matching ^[a-z_][a-z0-9_]*$)."
            )
        return cleaned

    @field_validator("agent_secret_encryption_key")
    @classmethod
    def validate_secret_encryption_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        try:
            Fernet(raw.encode("ascii"))
        except Exception as exc:
            raise ValueError(
                "AGENT_SECRET_ENCRYPTION_KEY must be a valid url-safe base64 32-byte Fernet key."
            ) from exc
        return SecretStr(raw)

    @field_validator("high_value_hmac_secret", "high_value_hmac_previous_secret")
    @classmethod
    def validate_high_value_hmac_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        if len(raw) < 32:
            raise ValueError(
                "HIGH_VALUE_HMAC_SECRET values must be at least 32 characters long."
            )
        return SecretStr(raw)

    @field_validator("gemini_api_key")
    @classmethod
    def normalize_optional_gemini_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        return SecretStr(raw) if raw else None

    @field_validator("delivery_fee_inr", "tax_rate", mode="before")
    @classmethod
    def validate_non_negative_decimal_str(cls, value: object, info) -> str:
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be a non-negative decimal value.")
        raw = str(value).strip()
        if not raw:
            raise ValueError(f"{info.field_name} must not be empty.")
        try:
            dec = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(
                f"{info.field_name} must be a valid decimal value."
            ) from exc
        if not dec.is_finite() or dec < Decimal("0"):
            raise ValueError(
                f"{info.field_name} must be a finite non-negative decimal value."
            )
        return raw


    @field_validator("mcp_allowed_hosts", mode="before")
    @classmethod
    def validate_mcp_allowed_hosts(cls, value: object) -> list[str]:
        hosts = _parse_str_list(value)
        if not hosts:
            raise ValueError("MCP_ALLOWED_HOSTS must contain at least one host.")
        for host in hosts:
            if host in ("*", "*:*") or "://" in host or "/" in host or " " in host:
                raise ValueError(
                    f"Invalid MCP_ALLOWED_HOSTS entry {host!r}; wildcards and schemes are forbidden."
                )
        return hosts

    @field_validator("mcp_allowed_origins", mode="before")
    @classmethod
    def validate_mcp_allowed_origins(cls, value: object) -> list[str]:
        origins = _parse_str_list(value)
        if not origins:
            raise ValueError("MCP_ALLOWED_ORIGINS must contain at least one origin.")
        for origin in origins:
            if origin == "*" or " " in origin:
                raise ValueError(
                    f"Invalid MCP_ALLOWED_ORIGINS entry {origin!r}; bare wildcard '*' is forbidden."
                )
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(
                    f"Invalid MCP_ALLOWED_ORIGINS entry {origin!r}; expected http(s) origin."
                )
        return origins

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def validate_cors_allowed_origins(cls, value: object) -> list[str]:
        origins = _parse_str_list(value)
        for origin in origins:
            if origin == "*":
                continue
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path not in ("", "/"):
                raise ValueError(
                    f"Invalid CORS_ALLOWED_ORIGINS entry {origin!r}; expected http(s) origin."
                )
        return origins

    @field_validator("rate_limit_redis_url")
    @classmethod
    def validate_rate_limit_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        parsed = urlparse(raw)
        if parsed.scheme not in ("redis", "rediss") or not parsed.netloc:
            raise ValueError(
                "RATE_LIMIT_REDIS_URL must be a valid redis:// or rediss:// URL."
            )
        return SecretStr(raw)

    @model_validator(mode="after")
    def validate_cors_credentials_policy(self) -> "Settings":
        if self.checkpointer_pool_max_size < self.checkpointer_pool_min_size:
            raise ValueError(
                "CHECKPOINTER_POOL_MAX_SIZE must be >= CHECKPOINTER_POOL_MIN_SIZE."
            )
        if self.cors_allow_credentials and "*" in self.cors_allowed_origins:
            raise ValueError(
                "CORS_ALLOW_CREDENTIALS=true cannot be combined with wildcard '*' origin."
            )
        if self.rate_limit_require_distributed:
            if not self.rate_limit_enabled:
                raise ValueError(
                    "RATE_LIMIT_REQUIRE_DISTRIBUTED=true requires RATE_LIMIT_ENABLED=true."
                )
            if self.rate_limit_backend != "redis":
                raise ValueError(
                    "RATE_LIMIT_REQUIRE_DISTRIBUTED=true requires RATE_LIMIT_BACKEND=redis."
                )
            if self.rate_limit_redis_url is None:
                raise ValueError(
                    "RATE_LIMIT_REQUIRE_DISTRIBUTED=true requires RATE_LIMIT_REDIS_URL."
                )
        elif self.rate_limit_backend == "redis" and self.rate_limit_redis_url is None:
            raise ValueError(
                "RATE_LIMIT_BACKEND=redis requires RATE_LIMIT_REDIS_URL to be configured."
            )
        return self

    @property
    def eval_token_endpoint_enabled(self) -> bool:
        """Return whether `POST /api/eval/token` is enabled.

        - Explicit `ENABLE_EVAL_TOKEN_ENDPOINT` always wins.
        - Otherwise enabled only in `development`/`testing`; fails closed in
          `staging` and `production`.
        """
        if "enable_eval_token_endpoint" in self.model_fields_set:
            return self.enable_eval_token_endpoint
        return self.app_env in ("development", "testing")

    @property
    def legacy_profile_create_enabled(self) -> bool:
        """Return whether unauthenticated `POST /api/profiles` is enabled.

        - Explicit `ENABLE_LEGACY_PROFILE_CREATE` always wins.
        - Otherwise enabled only in `development`/`testing`; fails closed in
          `staging` and `production`.
        """
        if "enable_legacy_profile_create" in self.model_fields_set:
            return self.enable_legacy_profile_create
        return self.app_env in ("development", "testing")

    @property
    def metrics_endpoint_enabled(self) -> bool:
        """Return whether `GET /metrics` is exposed.

        - Explicit `METRICS_ENABLED` always wins.
        - Otherwise disabled in `staging`/`production` unless explicitly enabled.
        """
        if "metrics_enabled" in self.model_fields_set:
            return self.metrics_enabled
        return self.app_env in ("development", "testing")

    @property
    def checkpointer_auto_setup_enabled(self) -> bool:
        """Return whether LangGraph checkpointer DDL may run automatically at runtime.

        - Explicit `CHECKPOINTER_AUTO_SETUP` always wins.
        - Otherwise enabled only in `development`/`testing`; defaults to `False`
          in `staging`/`production` so runtime DB roles stay least-privilege.
        """
        if "checkpointer_auto_setup" in self.model_fields_set:
            return self.checkpointer_auto_setup
        return self.app_env in ("development", "testing")

    def validate_production_secrets(self) -> None:
        """Fail fast at startup when required secrets are absent or placeholders in staging/production.

        - `HIGH_VALUE_HMAC_SECRET` is required (>= 32 chars, already enforced by field validator).
        - `HIGH_VALUE_HMAC_PREVIOUS_SECRET`, if set for rotation, must not be a placeholder.
        - `AGENT_SECRET_ENCRYPTION_KEY` is required (valid Fernet key, already enforced by field
          validator) because the LangGraph chat preview-secret vault is enabled.
        - Error messages name only the variable, never its value.
        """
        if self.app_env not in ("staging", "production"):
            return

        errors: list[str] = []

        hmac_secret = (
            self.high_value_hmac_secret.get_secret_value().strip()
            if self.high_value_hmac_secret is not None
            else ""
        )
        if not hmac_secret:
            errors.append(
                "HIGH_VALUE_HMAC_SECRET is required in staging and production environments."
            )
        elif _is_placeholder_secret(hmac_secret):
            errors.append(
                "HIGH_VALUE_HMAC_SECRET must not use a placeholder value in staging or production."
            )

        hmac_prev = (
            self.high_value_hmac_previous_secret.get_secret_value().strip()
            if self.high_value_hmac_previous_secret is not None
            else ""
        )
        if hmac_prev and _is_placeholder_secret(hmac_prev):
            errors.append(
                "HIGH_VALUE_HMAC_PREVIOUS_SECRET must not use a placeholder value in staging or production."
            )

        vault_key = (
            self.agent_secret_encryption_key.get_secret_value().strip()
            if self.agent_secret_encryption_key is not None
            else ""
        )
        if not vault_key:
            errors.append(
                "AGENT_SECRET_ENCRYPTION_KEY is required in staging and production environments "
                "because the chat preview-secret vault is enabled."
            )
        elif _is_placeholder_secret(vault_key):
            errors.append(
                "AGENT_SECRET_ENCRYPTION_KEY must not use a placeholder value in staging or production."
            )

        if errors:
            raise ValueError("Production secret validation failed: " + " ".join(errors))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance loaded from environment / `.env`."""
    return Settings()
