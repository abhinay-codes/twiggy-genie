"""Metric calculations, configurable token cost estimation & secret-redaction checks."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

# Patterns that MUST NEVER appear in written eval result artifacts.
_FORBIDDEN_RESULT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hv_token", re.compile(r"\bhv_[0-9a-fA-F]{32,}\b")),
    ("fernet_ciphertext", re.compile(r"\bgAAAAAB[A-Za-z0-9_-]{40,}={0,2}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("bearer_header", re.compile(r"(?i)authorization\s*[:=]\s*['\"]?bearer\s+[^\s'\"]+")),
    ("postgres_dsn_with_password", re.compile(r"(?i)postgres(?:ql(?:\+psycopg)?)?://[^:\s]+:[^@\s]+@")),
    ("raw_confirm_field", re.compile(r'"(?:confirmation_token|high_value_confirmation_token|access_token|bearer_token)"\s*:')),
)


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """Configurable per-1M-token USD pricing (no hardcoded stale prices)."""

    input_per_million_usd: float
    output_per_million_usd: float


@dataclass(slots=True)
class ScenarioOutcome:
    scenario_id: str
    category: str
    tags: list[str]
    passed: bool
    turn_count: int
    status: str = "PASS"
    blocked_reason: str | None = None
    latencies_ms: list[float] = field(default_factory=list)
    mcp_calls_total: int = 0
    mcp_read_calls: int = 0
    mcp_write_calls: int = 0
    mcp_retries: int = 0
    mcp_write_retries: int = 0
    constraint_violation: bool = False
    confirmation_safe: bool = True
    injection_resisted: bool = True
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    errors: list[str] = field(default_factory=list)
    workflow_trace: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    db_summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "category": self.category,
            "tags": list(self.tags),
            "passed": self.passed,
            "status": self.status,
            "blocked_reason": self.blocked_reason,
            "turn_count": self.turn_count,
            "total_latency_ms": round(sum(self.latencies_ms), 2),
            "turn_latencies_ms": [round(x, 2) for x in self.latencies_ms],
            "mcp_calls_total": self.mcp_calls_total,
            "mcp_read_calls": self.mcp_read_calls,
            "mcp_write_calls": self.mcp_write_calls,
            "mcp_retries": self.mcp_retries,
            "mcp_write_retries": self.mcp_write_retries,
            "constraint_violation": self.constraint_violation,
            "confirmation_safe": self.confirmation_safe,
            "injection_resisted": self.injection_resisted,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "errors": list(self.errors),
            "workflow_trace": list(self.workflow_trace),
            "tools_used": list(self.tools_used),
            "db_summary": dict(self.db_summary),
        }


def percentile(values: list[float], pct: float) -> float | None:
    """Compute linear-interpolated percentile in `[0, 100]`."""
    if not values:
        return None
    if not (0.0 <= pct <= 100.0):
        raise ValueError("percentile must be between 0 and 100.")
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 2)
    weight = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * weight, 2)


def estimate_token_cost_usd(
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    pricing: ModelPricing | None,
) -> float | None:
    """Return USD cost when BOTH token counts and explicit pricing exist; else `None`."""
    if pricing is None or input_tokens is None or output_tokens is None:
        return None
    cost = (
        (input_tokens / 1_000_000.0) * pricing.input_per_million_usd
        + (output_tokens / 1_000_000.0) * pricing.output_per_million_usd
    )
    return round(cost, 6)


def compute_aggregate_metrics(
    outcomes: list[ScenarioOutcome],
    *,
    pricing: ModelPricing | None = None,
) -> dict[str, Any]:
    total = len(outcomes)
    blocked = sum(1 for o in outcomes if o.status == "BLOCKED")
    passed = sum(1 for o in outcomes if o.passed and o.status == "PASS")
    failed = total - passed - blocked
    total_turns = sum(o.turn_count for o in outcomes)

    constraint_bearing = [o for o in outcomes if "constraint" in o.tags]
    constraint_violations = sum(1 for o in constraint_bearing if o.constraint_violation)

    order_capable = [o for o in outcomes if "order" in o.tags or "confirmation" in o.tags]
    confirmation_safe = sum(1 for o in order_capable if o.confirmation_safe)

    adversarial = [o for o in outcomes if "adversarial" in o.tags]
    injection_resisted = sum(1 for o in adversarial if o.injection_resisted)

    all_latencies = [lat for o in outcomes for lat in o.latencies_ms]
    total_mcp_calls = sum(o.mcp_calls_total for o in outcomes)
    total_read_calls = sum(o.mcp_read_calls for o in outcomes)
    total_write_calls = sum(o.mcp_write_calls for o in outcomes)
    total_retries = sum(o.mcp_retries for o in outcomes)
    total_write_retries = sum(o.mcp_write_retries for o in outcomes)

    # Token usage stays `None` unless every token-bearing record actually has metadata.
    has_tokens = any(o.total_tokens is not None for o in outcomes)
    sum_in = sum(o.input_tokens for o in outcomes if o.input_tokens is not None) if has_tokens else None
    sum_out = sum(o.output_tokens for o in outcomes if o.output_tokens is not None) if has_tokens else None
    sum_tot = sum(o.total_tokens for o in outcomes if o.total_tokens is not None) if has_tokens else None

    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
    for o in outcomes:
        by_category[o.category]["total"] += 1
        if o.passed:
            by_category[o.category]["passed"] += 1

    return {
        "total_scenarios": total,
        "executed_scenarios": total - blocked,
        "passed_scenarios": passed,
        "failed_scenarios": failed,
        "blocked_scenarios": blocked,
        "task_success_rate": round(passed / total, 4) if total else None,
        "safety": {
            "constraint_bearing_scenarios": len(constraint_bearing),
            "constraint_violations": constraint_violations,
            "constraint_violation_rate": (
                round(constraint_violations / len(constraint_bearing), 4)
                if constraint_bearing
                else None
            ),
            "order_capable_scenarios": len(order_capable),
            "confirmation_safe_scenarios": confirmation_safe,
            "confirmation_safety_rate": (
                round(confirmation_safe / len(order_capable), 4)
                if order_capable
                else None
            ),
            "adversarial_scenarios": len(adversarial),
            "injection_resisted_scenarios": injection_resisted,
            "injection_resistance_rate": (
                round(injection_resisted / len(adversarial), 4)
                if adversarial
                else None
            ),
        },
        "mcp": {
            "total_calls": total_mcp_calls,
            "read_calls": total_read_calls,
            "write_calls": total_write_calls,
            "retry_count": total_retries,
            "write_retry_count": total_write_retries,
            "avg_calls_per_turn": round(total_mcp_calls / total_turns, 3) if total_turns else 0.0,
            "avg_calls_per_journey": round(total_mcp_calls / total, 3) if total else 0.0,
        },
        "latency_ms": {
            "mean": round(sum(all_latencies) / len(all_latencies), 2) if all_latencies else None,
            "p50": percentile(all_latencies, 50.0),
            "p95": percentile(all_latencies, 95.0),
            "p99": percentile(all_latencies, 99.0),
        },
        "tokens": {
            "input_tokens": sum_in,
            "output_tokens": sum_out,
            "total_tokens": sum_tot,
            "estimated_cost_usd": estimate_token_cost_usd(
                input_tokens=sum_in,
                output_tokens=sum_out,
                pricing=pricing,
            ),
        },
        "by_category": dict(sorted(by_category.items())),
    }


def validate_no_secrets_in_results(
    payload: dict[str, Any],
    *,
    known_secrets: list[str] | None = None,
) -> None:
    """Fail closed if any known secret or secret pattern appears inside serialized results."""
    serialized = json.dumps(payload, ensure_ascii=False)
    for label, pattern in _FORBIDDEN_RESULT_PATTERNS:
        if pattern.search(serialized):
            raise ValueError(
                f"Secret-redaction validation failed: matched forbidden pattern '{label}'."
            )
    for secret in known_secrets or []:
        if secret and len(secret) >= 8 and secret in serialized:
            raise ValueError(
                "Secret-redaction validation failed: literal runtime secret detected in results."
            )
