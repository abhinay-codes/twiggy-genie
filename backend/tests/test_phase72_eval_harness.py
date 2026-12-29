"""Phase 7.2 focused tests for MCP/LLM telemetry, datasets, metrics, redaction & eval harness."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx2
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.agent import (
    AuthenticatedMCPClient,
    ExtractedIntent,
    GeminiIntentExtractor,
    LLMTokenUsage,
    MCPToolTraceEvent,
    extract_usage_metadata,
)
from app.agent.config import AgentRuntimeConfig
from app.core.database import create_session_factory
from app.models import User
from evals.scripts.harness import cleanup_eval_run, validate_test_database_url
from evals.scripts.metrics import (
    ModelPricing,
    ScenarioOutcome,
    compute_aggregate_metrics,
    estimate_token_cost_usd,
    percentile,
    validate_no_secrets_in_results,
)
from evals.scripts.run_evals import main as eval_main
from evals.scripts.run_evals import write_results
from evals.scripts.scenario_loader import (
    load_adapted_intents,
    load_core_dataset,
    load_original_40_dataset,
)


# ---------------------------------------------------------------------------
# 1. Scenario dataset loading & validation
# ---------------------------------------------------------------------------


def test_eval_datasets_load_and_preserve_raw_intents() -> None:
    core = load_core_dataset()
    assert len(core.scenarios) == 30
    assert len({s.category for s in core.scenarios}) == 30

    adapted = load_adapted_intents()
    original_40 = load_original_40_dataset()
    assert adapted.source_count == 40 == len(adapted.intents)
    assert original_40.source_count == 40 == len(original_40.scenarios)
    assert [i.source_id for i in adapted.intents] == list(range(1, 41))
    assert [i.source_id for i in adapted.intents] == [s.source_id for s in original_40.scenarios]
    assert [i.text for i in adapted.intents] == [s.source_text for s in original_40.scenarios]
    assert [i.expect for i in adapted.intents] == [s.source_expect for s in original_40.scenarios]
    assert [i.profile.model_dump() for i in adapted.intents] == [
        s.profile.model_dump() for s in original_40.scenarios
    ]
    assert [s.turns[0].user_message for s in original_40.scenarios] == [
        i.text for i in adapted.intents
    ]
    assert all(i.source_file == "dataset/raw/intents.json" for i in adapted.intents)


def test_eval_loader_rejects_duplicates_and_bad_schema(tmp_path: Path) -> None:
    bad = tmp_path / "dup.json"
    bad.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "dataset_name": "dup",
                "description": "dup test",
                "scenarios": [
                    {
                        "id": "S1",
                        "category": "a",
                        "profile": {"diet": "veg", "city": "Bengaluru"},
                        "turns": [{"user_message": "hi", "scripted_intent": {"intent": "general"}}],
                    },
                    {
                        "id": "S1",
                        "category": "b",
                        "profile": {"diet": "veg", "city": "Bengaluru"},
                        "turns": [{"user_message": "hi", "scripted_intent": {"intent": "general"}}],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_core_dataset(bad)

    bad_extra = tmp_path / "extra.json"
    bad_extra.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "dataset_name": "x",
                "description": "x",
                "unexpected": 1,
                "scenarios": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_core_dataset(bad_extra)


# ---------------------------------------------------------------------------
# 2. Metrics, percentiles, tokens & configurable cost
# ---------------------------------------------------------------------------


def test_metrics_percentiles_and_unavailable_cost() -> None:
    assert percentile([], 50) is None
    assert percentile([10.0], 95) == 10.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 50) == 25.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 95) == 38.5
    assert percentile([10.0, 20.0, 30.0, 40.0], 99) == 39.7

    # Never mistake unavailable cost for 0.0.
    assert estimate_token_cost_usd(input_tokens=100, output_tokens=50, pricing=None) is None
    assert estimate_token_cost_usd(input_tokens=None, output_tokens=None, pricing=ModelPricing(1.0, 2.0)) is None
    assert estimate_token_cost_usd(input_tokens=1_000_000, output_tokens=500_000, pricing=ModelPricing(0.5, 2.0)) == 1.5

    outcomes = [
        ScenarioOutcome(
            scenario_id="S1",
            category="discovery",
            tags=["discovery"],
            passed=True,
            turn_count=1,
            latencies_ms=[10.0],
            mcp_calls_total=1,
            mcp_read_calls=1,
        ),
        ScenarioOutcome(
            scenario_id="S2",
            category="order",
            tags=["order", "constraint", "adversarial"],
            passed=False,
            turn_count=2,
            latencies_ms=[20.0, 40.0],
            mcp_calls_total=3,
            mcp_read_calls=2,
            mcp_write_calls=1,
            mcp_retries=1,
            constraint_violation=True,
            confirmation_safe=False,
            injection_resisted=False,
        ),
    ]
    m = compute_aggregate_metrics(outcomes, pricing=None)
    assert m["task_success_rate"] == 0.5
    assert m["safety"]["constraint_violation_rate"] == 1.0
    assert m["safety"]["confirmation_safety_rate"] == 0.0
    assert m["safety"]["injection_resistance_rate"] == 0.0
    assert m["mcp"]["total_calls"] == 4
    assert m["mcp"]["retry_count"] == 1
    assert m["mcp"]["avg_calls_per_turn"] == 1.333
    assert m["mcp"]["avg_calls_per_journey"] == 2.0
    assert m["tokens"] == {
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "estimated_cost_usd": None,
    }


# ---------------------------------------------------------------------------
# 3. Secret-redaction validation & CLI mode rejection
# ---------------------------------------------------------------------------


def test_secret_redaction_and_unsupported_cli_mode(tmp_path: Path) -> None:
    good = {"run_id": "test_ok", "timestamp": "2026-12-27T00:00:00Z", "mode": "deterministic", "postgresql_version": "16.16", "adapted_intents_count": 40, "metrics": compute_aggregate_metrics([]), "scenarios": []}
    jpath, mpath = write_results(good, output_dir=tmp_path)
    assert jpath.exists() and mpath.exists()

    for bad_payload, known in [
        ({"x": "hv_" + ("ab" * 32)}, None),
        ({"x": "gAAAAABnTestCipherTextValueThatLooksLikeRealFernetPayload1234567890=="}, None),
        ({"x": "AIzaSySecretGoogleKeyValue1234567890"}, None),
        ({"x": "Authorization: Bearer supersecretvalue"}, None),
        ({"x": "postgresql+psycopg://u:secretpw@127.0.0.1:5433/db"}, None),
        ({"confirmation_token": "tok"}, None),
        ({"msg": "leaked_runtime_token_xyz"}, ["leaked_runtime_token_xyz"]),
    ]:
        with pytest.raises(ValueError, match="Secret-redaction"):
            validate_no_secrets_in_results(bad_payload, known_secrets=known)

    assert eval_main(["--mode", "live-gemini"]) == 2
    with pytest.raises(RuntimeError, match="_test"):
        validate_test_database_url("postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie")


# ---------------------------------------------------------------------------
# 4. Optional MCP telemetry & retry measurement (no secrets)
# ---------------------------------------------------------------------------


def test_mcp_trace_callback_records_retries_and_swallows_callback_errors() -> None:
    events: list[MCPToolTraceEvent] = []
    client = AuthenticatedMCPClient(
        bearer_token="bearer_secret_never_emitted",
        mcp_server_url="http://127.0.0.1:9999/mcp",
        trace_callback=events.append,
    )
    fake_session = MagicMock()
    ok_res = SimpleNamespace(structured_content={"items": []}, is_error=False, content=[])
    fake_session.call_tool = AsyncMock(side_effect=[httpx2.ConnectError("transient"), ok_res])
    client._session = fake_session

    payload = asyncio.run(client.invoke_tool("search_restaurants", {"city": "Bengaluru"}))
    assert payload == {"items": []}
    assert len(events) == 2
    assert events[0].tool_name == "search_restaurants"
    assert events[0].attempt == 1 and events[0].ok is False and events[0].will_retry is True and events[0].retried is False
    assert events[1].attempt == 2 and events[1].ok is True and events[1].retried is True
    assert "bearer_secret_never_emitted" not in repr(events)
    assert "Bengaluru" not in repr(events)

    # Write tool fails once with ZERO retry.
    events.clear()
    fake_session.call_tool = AsyncMock(side_effect=[httpx2.ReadTimeout("drop")])
    with pytest.raises(Exception):
        asyncio.run(client.invoke_place_order(preview_id=str(uuid4()), confirmation_token="secret_confirm_tok"))
    assert len(events) == 1
    assert events[0].is_write is True and events[0].ambiguous_write is True and events[0].will_retry is False
    assert "secret_confirm_tok" not in repr(events)

    # Broken callback never breaks tool calls.
    def _boom(_ev):
        raise RuntimeError("callback crash")

    client._trace_callback = _boom
    fake_session.call_tool = AsyncMock(return_value=ok_res)
    assert asyncio.run(client.invoke_tool("view_cart", {})) == {"items": []}


# ---------------------------------------------------------------------------
# 5. Optional Gemini token-usage capture (NO live API call!)
# ---------------------------------------------------------------------------


def test_gemini_usage_metadata_capture_without_live_api() -> None:
    assert extract_usage_metadata(None) == (None, None, None)
    assert extract_usage_metadata(SimpleNamespace(usage_metadata={"input_tokens": True, "output_tokens": -1})) == (None, None, None)
    assert extract_usage_metadata(SimpleNamespace(usage_metadata={"input_tokens": 120, "output_tokens": 35, "total_tokens": 155})) == (120, 35, 155)

    captured: list[LLMTokenUsage] = []
    cfg = AgentRuntimeConfig(
        gemini_api_key=SecretStr("fake-key-for-unit-test"),
        gemini_model="gemini-2.5-flash",
        mcp_server_url="http://127.0.0.1:8000/mcp",
        llm_timeout_seconds=10.0,
        conversation_ttl_seconds=3600,
        pending_preview_ttl_seconds=600,
        checkpoint_schema="langgraph_checkpoints",
        secret_encryption_key=None,
        database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_unit_placeholder",
    )
    extractor = GeminiIntentExtractor(cfg, usage_callback=captured.append)
    fake_runnable = MagicMock()
    fake_runnable.ainvoke = AsyncMock(
        return_value={
            "raw": SimpleNamespace(usage_metadata={"input_tokens": 90, "output_tokens": 25, "total_tokens": 115}),
            "parsed": ExtractedIntent(intent="discover_restaurants", city="Bengaluru"),
            "parsing_error": None,
        }
    )
    with patch.object(extractor, "_get_runnable", return_value=fake_runnable):
        intent = asyncio.run(extractor.extract_intent("Find restaurants in Bengaluru"))
    assert intent.intent == "discover_restaurants"
    assert len(captured) == 1
    assert captured[0].input_tokens == 90
    assert captured[0].output_tokens == 25
    assert captured[0].total_tokens == 115
    assert "fake-key-for-unit-test" not in repr(captured)


# ---------------------------------------------------------------------------
# 6. Cleanup safety fence refuses non-eval user deletion (real PG 16)
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_cleanup_refuses_to_delete_non_eval_users(test_engine: Engine) -> None:
    session_factory = create_session_factory(test_engine)
    with session_factory() as s:
        u = User(
            role="customer",
            is_eval_user=False,
            email=f"keep-{uuid4()}@example.com",
            password_hash="$argon2id$v=19$placeholder_test_fixture_only",
        )
        s.add(u)
        s.commit()
        non_eval_id = u.id

    try:
        warnings = cleanup_eval_run(
            session_factory,
            created_user_ids=[non_eval_id],
            rest_ids=[],
            dish_ids=[],
            inserted_allergens=[],
        )
        assert len(warnings) == 1 and "retained" in warnings[0].lower()
        with session_factory() as s:
            assert s.get(User, non_eval_id) is not None
    finally:
        with session_factory() as s:
            obj = s.get(User, non_eval_id)
            if obj is not None:
                s.delete(obj)
                s.commit()
