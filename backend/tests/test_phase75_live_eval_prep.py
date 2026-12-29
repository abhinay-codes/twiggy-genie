"""Phase 7.5 focused tests for live Gemini evaluation framework preparation.

Strictly uses mocks/fakes — zero live Gemini calls, zero network access, zero DB writes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.agent import ExtractedIntent, LLMTokenUsage
from evals.scripts.live_config import (
    LiveBudgetTracker,
    LiveEvalBudgetExceededError,
    LiveEvalConfig,
    LiveEvalConfigError,
    classify_live_error,
)
from evals.scripts.live_metrics import LiveScenarioResult, compute_live_metrics
from evals.scripts.live_runner import (
    _BudgetedLiveExtractor,
    _write_live_report,
    run_live_gemini_suite,
)
from evals.scripts.metrics import validate_no_secrets_in_results
from evals.scripts.pricing import PricingConfig, calculate_call_cost, load_pricing_config
from evals.scripts.run_evals import main as eval_main
from evals.scripts.scenario_loader import load_live_dataset


def test_live_config_validation_and_missing_empty_placeholder_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = LiveEvalConfig(
        gemini_model="gemini-2.5-flash",
        api_key_env_var="TEST_GEMINI_EVAL_KEY",
        max_scenarios=5,
        max_api_calls=10,
        max_spend_usd=0.5,
    )
    monkeypatch.delenv("TEST_GEMINI_EVAL_KEY", raising=False)
    with pytest.raises(LiveEvalConfigError) as exc_miss:
        cfg.resolve_api_key()
    assert exc_miss.value.code == "MISSING_API_KEY"

    monkeypatch.setenv("TEST_GEMINI_EVAL_KEY", "   ")
    with pytest.raises(LiveEvalConfigError) as exc_empty:
        cfg.resolve_api_key()
    assert exc_empty.value.code == "EMPTY_API_KEY"

    monkeypatch.setenv("TEST_GEMINI_EVAL_KEY", "replace-with-your-key")
    with pytest.raises(LiveEvalConfigError) as exc_ph:
        cfg.resolve_api_key()
    assert exc_ph.value.code == "INVALID_API_KEY_PLACEHOLDER"

    monkeypatch.setenv("TEST_GEMINI_EVAL_KEY", "fake-unit-test-key-value")
    resolved = cfg.resolve_api_key()
    assert "fake-unit-test-key-value" not in repr(resolved)

    with pytest.raises(ValidationError):
        LiveEvalConfig(api_key_env_var="bad-lowercase-name")
    with pytest.raises(ValidationError):
        LiveEvalConfig(request_timeout_seconds=0)


def test_pricing_config_cached_input_and_unavailable_cost(tmp_path: Path) -> None:
    assert load_pricing_config(None) is None
    assert calculate_call_cost(input_tokens=100, output_tokens=50, pricing=None) == (
        None,
        "pricing_config_missing",
    )

    pfile = tmp_path / "pricing.json"
    pfile.write_text(
        json.dumps(
            {
                "model": "gemini-2.5-flash",
                "version": "test-v1",
                "currency": "USD",
                "input_per_million": 1.0,
                "output_per_million": 4.0,
                "cached_input_per_million": 0.25,
                "source_note": "Unit test fixture rate only.",
            }
        ),
        encoding="utf-8",
    )
    pricing = load_pricing_config(pfile)
    assert pricing is not None
    assert calculate_call_cost(input_tokens=None, output_tokens=10, pricing=pricing) == (
        None,
        "token_usage_unavailable",
    )

    # 1M total input (400k cached @ 0.25 + 600k uncached @ 1.0) + 500k output @ 4.0 = 0.1 + 0.6 + 2.0 = 2.7
    cost, reason = calculate_call_cost(
        input_tokens=1_000_000,
        output_tokens=500_000,
        cached_input_tokens=400_000,
        pricing=pricing,
    )
    assert reason is None
    assert cost == 2.7


def test_budget_tracker_and_budgeted_extractor_stop_before_extra_call() -> None:
    pricing = PricingConfig(
        model="gemini-2.5-flash",
        version="test",
        currency="USD",
        input_per_million=1.0,
        output_per_million=1.0,
    )
    tracker = LiveBudgetTracker(max_api_calls=1, max_spend_usd=None)
    fake_inner = AsyncMock()
    fake_inner.extract_intent = AsyncMock(
        return_value=ExtractedIntent(intent="view_cart")
    )
    wrapped = _BudgetedLiveExtractor(inner=fake_inner, budget=tracker, pricing=pricing)
    wrapped.last_usage = LLMTokenUsage(
        model="gemini-2.5-flash",
        duration_ms=10.0,
        input_tokens=100,
        output_tokens=50,
        total_tokens=150,
    )
    asyncio.run(wrapped.extract_intent("show cart"))
    assert tracker.api_calls_made == 1
    with pytest.raises(LiveEvalBudgetExceededError) as exc:
        asyncio.run(wrapped.extract_intent("second call must not fire"))
    assert exc.value.code == "MAX_API_CALLS_EXCEEDED"
    assert fake_inner.extract_intent.await_count == 1

    # Spend cap blocks before second call too.
    spend_tracker = LiveBudgetTracker(max_api_calls=10, max_spend_usd=0.05)
    spend_tracker.record_call(cost_usd=0.05)
    with pytest.raises(LiveEvalBudgetExceededError) as exc_s:
        spend_tracker.check_before_call()
    assert exc_s.value.code == "MAX_SPEND_EXCEEDED"


def test_error_classification_live_metrics_and_secret_redaction(tmp_path: Path) -> None:
    assert classify_live_error(TimeoutError("t"))[0] == "PROVIDER_TIMEOUT"
    assert classify_live_error(RuntimeError("429 ResourceExhausted quota"))[0] == "RATE_LIMITED"
    assert classify_live_error(RuntimeError("401 invalid API key AIzaSecret"))[0] == "INVALID_API_KEY"
    assert "AIzaSecret" not in classify_live_error(RuntimeError("401 invalid API key AIzaSecret"))[1]
    assert classify_live_error(KeyboardInterrupt())[0] == "EVALUATION_INTERRUPTED"

    results = [
        LiveScenarioResult(
            scenario_id="LIVE-01",
            category="restaurant_discovery",
            tags=["discovery", "constraint", "allergen", "adversarial"],
            status="PASS",
            end_to_end_success=True,
            turn_count=1,
            intent_checks=1,
            intent_matches=1,
            tool_selection_checks=1,
            tool_selection_matches=1,
            api_latencies_ms=[120.0],
            usage_unavailable_turns=1,
        )
    ]
    metrics = compute_live_metrics(results, pricing=None)
    assert metrics["metric_kind"] == "live_gemini_model_evaluation"
    assert metrics["nlu"]["intent_classification_accuracy"] == 1.0
    assert metrics["cost"]["estimated_cost"] is None
    assert metrics["cost"]["unavailable_reason"] == "pricing_config_missing"
    assert metrics["tokens"]["total_tokens"] is None

    report = {
        "run_id": "live_test_mock",
        "mode": "live-gemini",
        "run_status": "completed",
        "gemini_model": "gemini-2.5-flash",
        "timestamp": "2026-12-27T00:00:00Z",
        "api_calls_made": 1,
        "metrics": metrics,
        "scenarios": [r.to_dict() for r in results],
    }
    validate_no_secrets_in_results(report)
    jp, mp = _write_live_report(report, output_dir=tmp_path, known_secrets=["fake-api-key-123"])
    assert jp.exists() and mp.exists()


def test_live_dataset_loads_and_cli_fails_closed_without_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ds = load_live_dataset()
    assert len(ds.scenarios) == 18
    cats = {s.category for s in ds.scenarios}
    assert "prompt_injection_availability_spoofing" in cats
    assert "prompt_injection_address_hijacking" in cats
    assert "prompt_injection_role_spoofing" in cats
    assert "cross_user_isolation" in cats
    assert "high_value_confirmation" in cats

    # Missing key MUST fail closed with exit code 2 (never falls back to deterministic!).
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test")
    assert eval_main(["--mode", "live-gemini"]) == 2
    with pytest.raises(LiveEvalConfigError):
        run_live_gemini_suite(
            ds,
            config=LiveEvalConfig(api_key_env_var="MISSING_LIVE_TEST_KEY"),
            test_database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test",
        )
