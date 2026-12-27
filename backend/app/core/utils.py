"""Shared framework-independent utility helpers for Twiggy Genie.

Rules:
- Must never import from `app.services`, `app.repositories`, `app.api`, or web frameworks.
- Keep helpers minimal, deterministic, and side-effect free.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import overload

_TWO_PLACES = Decimal("0.01")


@overload
def to_utc(dt: datetime) -> datetime: ...


@overload
def to_utc(dt: None) -> None: ...


def to_utc(dt: datetime | None) -> datetime | None:
    """Normalize a datetime value to UTC (naive datetimes are treated as UTC)."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def quantize_money(value: Decimal) -> Decimal:
    """Quantize a `Decimal` monetary amount to 2 decimal places using `ROUND_HALF_UP`."""
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def normalize_optional_text(value: str | None) -> str | None:
    """Strip surrounding whitespace and convert empty/blank strings to `None`."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None
