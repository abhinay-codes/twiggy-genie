"""Safe configuration, API-key resolution, budget gates, and error classification for live evals."""

from __future__ import annotations

import os
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RESULTS_DIR = REPO_ROOT / "evals" / "results"
_ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


class LiveEvalConfigError(ValueError):
    """Raised when live Gemini evaluation configuration or API key is missing/invalid."""

    def __init__(self, message: str, *, code: str = "LIVE_EVAL_CONFIG_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LiveEvalBudgetExceededError(RuntimeError):
    """Raised BEFORE issuing an additional live Gemini API call when a limit is reached."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LiveEvalConfig(BaseModel):
    """Validated configuration for opt-in `--mode live-gemini` evaluations."""

    model_config = ConfigDict(extra="forbid")

    gemini_model: str = Field(default="gemini-2.5-flash", min_length=1)
    api_key_env_var: str = Field(default="GEMINI_API_KEY", min_length=1)
    request_timeout_seconds: float = Field(default=20.0, gt=0, le=120.0)
    max_scenarios: int | None = Field(default=None, ge=1, le=1000)
    max_api_calls: int | None = Field(default=None, ge=1, le=10000)
    max_spend_usd: float | None = Field(default=None, ge=0.0)
    pricing_config_path: Path | None = None
    output_dir: Path = DEFAULT_RESULTS_DIR

    @field_validator("api_key_env_var")
    @classmethod
    def validate_env_var_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not _ENV_VAR_RE.match(cleaned):
            raise ValueError(
                "api_key_env_var must be a valid uppercase environment variable name."
            )
        return cleaned

    @field_validator("gemini_model")
    @classmethod
    def strip_model_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("gemini_model must not be blank.")
        return cleaned

    def resolve_api_key(self) -> SecretStr:
        """Read the API key strictly from process env (never prints or falls back silently)."""
        if self.api_key_env_var not in os.environ:
            raise LiveEvalConfigError(
                f"Required API key environment variable '{self.api_key_env_var}' is not set. "
                "Live Gemini evaluation will not run or fall back to deterministic mode.",
                code="MISSING_API_KEY",
            )
        raw = os.environ[self.api_key_env_var].strip()
        if not raw:
            raise LiveEvalConfigError(
                f"API key environment variable '{self.api_key_env_var}' is empty. "
                "Supply a real key via environment configuration to activate live mode.",
                code="EMPTY_API_KEY",
            )
        if raw.lower().startswith("replace-with"):
            raise LiveEvalConfigError(
                f"API key environment variable '{self.api_key_env_var}' still contains a placeholder value.",
                code="INVALID_API_KEY_PLACEHOLDER",
            )
        return SecretStr(raw)


class LiveBudgetTracker:
    """Tracks API calls and accumulated cost and enforces hard caps BEFORE each call."""

    def __init__(self, *, max_api_calls: int | None, max_spend_usd: float | None) -> None:
        self.max_api_calls = max_api_calls
        self.max_spend_usd = max_spend_usd
        self.api_calls_made = 0
        self.accumulated_cost_usd = 0.0

    def check_before_call(self) -> None:
        if self.max_api_calls is not None and self.api_calls_made >= self.max_api_calls:
            raise LiveEvalBudgetExceededError(
                f"Reached max_api_calls limit ({self.max_api_calls}); stopping before next call.",
                code="MAX_API_CALLS_EXCEEDED",
            )
        if (
            self.max_spend_usd is not None
            and self.accumulated_cost_usd >= self.max_spend_usd
        ):
            raise LiveEvalBudgetExceededError(
                f"Reached max_spend_usd limit ({self.max_spend_usd:.6f}); stopping before next call.",
                code="MAX_SPEND_EXCEEDED",
            )

    def record_call(self, *, cost_usd: float | None) -> None:
        self.api_calls_made += 1
        if cost_usd is not None:
            self.accumulated_cost_usd += cost_usd


def classify_live_error(exc: BaseException) -> tuple[str, str]:
    """Map provider/runtime failures into safe structured `(code, message)` without secrets."""
    if isinstance(exc, LiveEvalConfigError):
        return exc.code, exc.message
    if isinstance(exc, LiveEvalBudgetExceededError):
        return exc.code, exc.message
    if isinstance(exc, KeyboardInterrupt):
        return "EVALUATION_INTERRUPTED", "Live evaluation interrupted by user."
    if isinstance(exc, TimeoutError):
        return "PROVIDER_TIMEOUT", "Gemini API request timed out."

    name = type(exc).__name__.lower()
    raw_msg = str(exc).lower()

    if "api key" in raw_msg or "unauthenticated" in name or "permissiondenied" in name or "401" in raw_msg or "403" in raw_msg:
        return "INVALID_API_KEY", "Gemini API rejected the configured credential."
    if "resourceexhausted" in name or "ratelimit" in name or "429" in raw_msg or "quota" in raw_msg:
        return "RATE_LIMITED", "Gemini API rate limit or quota exceeded."
    if "timeout" in name or "timed out" in raw_msg:
        return "PROVIDER_TIMEOUT", "Gemini API request timed out."
    if "output" in name or "validation" in name or "malformed" in raw_msg:
        return "MALFORMED_MODEL_RESPONSE", "Gemini returned malformed structured output."
    return "PROVIDER_ERROR", f"Gemini evaluation error ({type(exc).__name__})."
