"""Centralized application configuration powered by pydantic-settings."""

from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    """Application and database settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = Field(default="Twiggy Genie API", min_length=1)
    app_env: Literal["development", "testing", "staging", "production"] = "development"
    debug: bool = False

    database_url: str = Field(..., min_length=1)
    test_database_url: str | None = None

    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=200)
    db_pool_timeout: int = Field(default=30, ge=1, le=300)
    db_pool_recycle: int = Field(default=1800, ge=0)
    db_echo: bool = False

    # Checkout & ETA defaults (MVP recommendations from PHYSICAL_SCHEMA_DESIGN.md Section 14)
    preview_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    delivery_fee_inr: str = Field(default="0.00")
    tax_rate: str = Field(default="0.00")
    eta_road_factor: float = Field(default=1.3, gt=0)
    eta_avg_speed_kmh: float = Field(default=20.0, gt=0)
    eta_handoff_minutes: int = Field(default=5, ge=0)
    eta_default_travel_minutes: int = Field(default=15, ge=1)

    # Guarded deterministic order simulator (disabled by default; eval_user only)
    enable_order_simulator: bool = False

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("DATABASE_URL must not be empty.")
        return cleaned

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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance loaded from environment / `.env`."""
    return Settings()
