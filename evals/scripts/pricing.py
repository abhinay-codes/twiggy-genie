"""Configurable pricing model and token-cost estimator for live Gemini evaluations.

Never hardcodes stale Gemini pricing and never mistakes unavailable pricing or
missing token counts for zero cost (`None` with an explicit reason string).
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class PricingConfig(BaseModel):
    """Explicit per-1M-token pricing configuration supplied by the evaluator."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(..., min_length=1)
    version: str = Field(..., min_length=1)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    input_per_million: float = Field(..., ge=0)
    output_per_million: float = Field(..., ge=0)
    cached_input_per_million: float | None = Field(default=None, ge=0)
    source_note: str | None = None


def load_pricing_config(path: Path | None) -> PricingConfig | None:
    """Load and validate an optional pricing JSON file; returns `None` when omitted."""
    if path is None:
        return None
    if not path.exists():
        raise FileNotFoundError(f"Pricing configuration file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return PricingConfig.model_validate(raw)


def calculate_call_cost(
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None = None,
    pricing: PricingConfig | None,
) -> tuple[float | None, str | None]:
    """Compute `(estimated_cost, unavailable_reason)` without inventing values."""
    if pricing is None:
        return None, "pricing_config_missing"
    if input_tokens is None or output_tokens is None:
        return None, "token_usage_unavailable"
    if input_tokens < 0 or output_tokens < 0:
        return None, "invalid_token_counts"

    cached = 0
    if cached_input_tokens is not None and cached_input_tokens > 0:
        cached = min(cached_input_tokens, input_tokens)

    billable_uncached_input = input_tokens - cached
    input_cost = (billable_uncached_input / 1_000_000.0) * pricing.input_per_million
    cached_rate = (
        pricing.cached_input_per_million
        if pricing.cached_input_per_million is not None
        else pricing.input_per_million
    )
    cached_cost = (cached / 1_000_000.0) * cached_rate
    output_cost = (output_tokens / 1_000_000.0) * pricing.output_per_million
    return round(input_cost + cached_cost + output_cost, 8), None
