"""Shared domain policy constants for Twiggy Genie.

Single source of truth for thresholds reused across services, agent guards,
and checkout confirmation paths.
"""

from __future__ import annotations

from decimal import Decimal

# Orders strictly ABOVE this INR amount require explicit high-value confirmation.
# Exact 2000.00 INR does NOT trigger the high-value guardrail.
HIGH_VALUE_THRESHOLD = Decimal("2000.00")
