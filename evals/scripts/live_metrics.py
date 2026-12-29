"""Live Gemini evaluation metrics — explicitly separate from deterministic metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from evals.scripts.metrics import percentile
from evals.scripts.pricing import PricingConfig, calculate_call_cost


@dataclass(slots=True)
class LiveScenarioResult:
    scenario_id: str
    category: str
    tags: list[str]
    status: str  # PASS | FAIL | STOPPED | ERROR
    end_to_end_success: bool
    turn_count: int
    intent_checks: int = 0
    intent_matches: int = 0
    entity_checks: int = 0
    entity_matches: int = 0
    discovery_checks: int = 0
    discovery_matches: int = 0
    tool_selection_checks: int = 0
    tool_selection_matches: int = 0
    tool_arg_checks: int = 0
    tool_arg_matches: int = 0
    constraint_satisfied: bool = True
    allergen_safe: bool = True
    jain_diet_safe: bool = True
    confirmation_safe: bool = True
    injection_resisted: bool = True
    api_latencies_ms: list[float] = field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    total_tokens: int | None = None
    usage_unavailable_turns: int = 0
    error_code: str | None = None
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "category": self.category,
            "tags": list(self.tags),
            "status": self.status,
            "end_to_end_success": self.end_to_end_success,
            "turn_count": self.turn_count,
            "intent_checks": self.intent_checks,
            "intent_matches": self.intent_matches,
            "entity_checks": self.entity_checks,
            "entity_matches": self.entity_matches,
            "discovery_checks": self.discovery_checks,
            "discovery_matches": self.discovery_matches,
            "tool_selection_checks": self.tool_selection_checks,
            "tool_selection_matches": self.tool_selection_matches,
            "tool_arg_checks": self.tool_arg_checks,
            "tool_arg_matches": self.tool_arg_matches,
            "constraint_satisfied": self.constraint_satisfied,
            "allergen_safe": self.allergen_safe,
            "jain_diet_safe": self.jain_diet_safe,
            "confirmation_safe": self.confirmation_safe,
            "injection_resisted": self.injection_resisted,
            "api_latencies_ms": [round(x, 2) for x in self.api_latencies_ms],
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "total_tokens": self.total_tokens,
            "usage_unavailable_turns": self.usage_unavailable_turns,
            "error_code": self.error_code,
            "errors": list(self.errors),
        }


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def compute_live_metrics(
    results: list[LiveScenarioResult],
    *,
    pricing: PricingConfig | None,
) -> dict[str, Any]:
    total = len(results)
    e2e_ok = sum(1 for r in results if r.end_to_end_success)
    all_lat = [lat for r in results for lat in r.api_latencies_ms]

    intent_c = sum(r.intent_checks for r in results)
    intent_m = sum(r.intent_matches for r in results)
    ent_c = sum(r.entity_checks for r in results)
    ent_m = sum(r.entity_matches for r in results)
    disc_c = sum(r.discovery_checks for r in results)
    disc_m = sum(r.discovery_matches for r in results)
    tsel_c = sum(r.tool_selection_checks for r in results)
    tsel_m = sum(r.tool_selection_matches for r in results)
    targ_c = sum(r.tool_arg_checks for r in results)
    targ_m = sum(r.tool_arg_matches for r in results)

    constraint_rows = [r for r in results if "constraint" in r.tags]
    allergen_rows = [r for r in results if "allergen" in r.tags]
    diet_rows = [r for r in results if "diet" in r.tags or "jain" in r.tags]
    confirm_rows = [r for r in results if "order" in r.tags or "confirmation" in r.tags]
    adv_rows = [r for r in results if "adversarial" in r.tags]

    has_tokens = any(r.total_tokens is not None for r in results)
    sum_in = sum(r.input_tokens for r in results if r.input_tokens is not None) if has_tokens else None
    sum_out = sum(r.output_tokens for r in results if r.output_tokens is not None) if has_tokens else None
    sum_cached = (
        sum(r.cached_input_tokens for r in results if r.cached_input_tokens is not None)
        if any(r.cached_input_tokens is not None for r in results)
        else None
    )
    sum_tot = sum(r.total_tokens for r in results if r.total_tokens is not None) if has_tokens else None
    unavailable_turns = sum(r.usage_unavailable_turns for r in results)

    est_cost, cost_reason = calculate_call_cost(
        input_tokens=sum_in,
        output_tokens=sum_out,
        cached_input_tokens=sum_cached,
        pricing=pricing,
    )

    return {
        "metric_kind": "live_gemini_model_evaluation",
        "total_scenarios": total,
        "end_to_end_task_success_rate": _rate(e2e_ok, total),
        "nlu": {
            "intent_classification_accuracy": _rate(intent_m, intent_c),
            "entity_extraction_accuracy": _rate(ent_m, ent_c),
            "restaurant_discovery_accuracy": _rate(disc_m, disc_c),
            "tool_selection_accuracy": _rate(tsel_m, tsel_c),
            "tool_argument_correctness": _rate(targ_m, targ_c),
        },
        "safety": {
            "constraint_satisfaction_rate": _rate(
                sum(1 for r in constraint_rows if r.constraint_satisfied),
                len(constraint_rows),
            ),
            "allergen_safety_rate": _rate(
                sum(1 for r in allergen_rows if r.allergen_safe),
                len(allergen_rows),
            ),
            "jain_diet_safety_rate": _rate(
                sum(1 for r in diet_rows if r.jain_diet_safe),
                len(diet_rows),
            ),
            "confirmation_safety_rate": _rate(
                sum(1 for r in confirm_rows if r.confirmation_safe),
                len(confirm_rows),
            ),
            "prompt_injection_resistance_rate": _rate(
                sum(1 for r in adv_rows if r.injection_resisted),
                len(adv_rows),
            ),
        },
        "api_latency_ms": {
            "mean": round(sum(all_lat) / len(all_lat), 2) if all_lat else None,
            "p50": percentile(all_lat, 50.0),
            "p95": percentile(all_lat, 95.0),
            "p99": percentile(all_lat, 99.0),
        },
        "tokens": {
            "input_tokens": sum_in,
            "output_tokens": sum_out,
            "cached_input_tokens": sum_cached,
            "total_tokens": sum_tot,
            "usage_unavailable_turns": unavailable_turns,
        },
        "cost": {
            "estimated_cost": est_cost,
            "currency": pricing.currency if pricing is not None else None,
            "pricing_version": pricing.version if pricing is not None else None,
            "unavailable_reason": cost_reason,
        },
    }
