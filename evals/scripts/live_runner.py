"""Opt-in live Gemini evaluation runner (never invoked by pytest or CI).

Security & cost invariants:
- Fails closed on missing, empty, or placeholder API keys (never falls back to
  deterministic mode).
- Enforces `max_scenarios`, `max_api_calls`, and `max_spend_usd` BEFORE each
  model invocation.
- Wraps `GeminiIntentExtractor` with `usage_callback` to capture real token
  counts and latency without exposing prompts, API keys, bearer tokens, or
  confirmation tokens in logs or output artifacts.
- Preserves all existing FastAPI, MCP, LangGraph, diet/allergen, confirmation,
  and secret-vault safeguards unchanged.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import psycopg
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import delete, func, select, text

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agent import (  # noqa: E402
    GeminiIntentExtractor,
    LLMTokenUsage,
    MCPToolTraceEvent,
    PostgresCheckpointerManager,
    to_psycopg_dsn,
)
from app.agent.config import AgentRuntimeConfig  # noqa: E402
from app.api.chat import (  # noqa: E402
    get_chat_checkpointer,
    get_intent_extractor,
    get_mcp_trace_callback,
)
from app.core.database import create_db_engine, create_session_factory, get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.mcp import MCP_ENDPOINT_PATH  # noqa: E402
from app.models import (  # noqa: E402
    AgentConversation,
    AgentPendingPreview,
    Allergen,
    Cart,
    CartItem,
    Dish,
    DishAllergen,
    Order,
    OrderItem,
    OrderPreview,
    Restaurant,
    User,
)
from evals.scripts.harness import (  # noqa: E402
    _ensure_migrations_at_head,
    run_live_uvicorn,
    validate_test_database_url,
)
from evals.scripts.live_config import (  # noqa: E402
    LiveBudgetTracker,
    LiveEvalBudgetExceededError,
    LiveEvalConfig,
    classify_live_error,
)
from evals.scripts.live_metrics import LiveScenarioResult, compute_live_metrics  # noqa: E402
from evals.scripts.metrics import validate_no_secrets_in_results  # noqa: E402
from evals.scripts.pricing import PricingConfig, calculate_call_cost, load_pricing_config  # noqa: E402
from evals.scripts.scenario_loader import LiveGeminiDataset  # noqa: E402
from scripts.seed_dataset import seed_database  # noqa: E402


class _BudgetedLiveExtractor:
    """Wraps `GeminiIntentExtractor` to enforce call/spend caps BEFORE every API call."""

    def __init__(
        self,
        *,
        inner: GeminiIntentExtractor,
        budget: LiveBudgetTracker,
        pricing: PricingConfig | None,
    ) -> None:
        self._inner = inner
        self._budget = budget
        self._pricing = pricing
        self.last_intent: Any | None = None
        self.last_usage: LLMTokenUsage | None = None

    async def extract_intent(self, user_message: str, **kwargs: Any) -> Any:
        self._budget.check_before_call()
        self.last_usage = None
        self.last_intent = None
        intent = await self._inner.extract_intent(user_message, **kwargs)
        self.last_intent = intent
        in_tok = self.last_usage.input_tokens if self.last_usage else None
        out_tok = self.last_usage.output_tokens if self.last_usage else None
        cost, _reason = calculate_call_cost(
            input_tokens=in_tok,
            output_tokens=out_tok,
            pricing=self._pricing,
        )
        self._budget.record_call(cost_usd=cost)
        return intent


def render_live_markdown_summary(report: dict[str, Any]) -> str:
    m = report["metrics"]
    nlu = m["nlu"]
    safety = m["safety"]
    lat = m["api_latency_ms"]
    tok = m["tokens"]
    cost = m["cost"]
    lines = [
        f"# Twiggy Genie Live Gemini Evaluation — `{report['run_id']}`",
        "",
        f"- **Mode:** `{report['mode']}` (model: `{report['gemini_model']}`)",
        f"- **Run Status:** `{report['run_status']}`",
        f"- **Timestamp:** `{report['timestamp']}`",
        f"- **Scenarios:** `{m['total_scenarios']}` (E2E TSR: `{m['end_to_end_task_success_rate']}`)",
        f"- **API Calls Made:** `{report['api_calls_made']}`",
        "",
        "## Live Model NLU Metrics",
        f"- Intent Classification Accuracy: `{nlu['intent_classification_accuracy']}`",
        f"- Entity Extraction Accuracy: `{nlu['entity_extraction_accuracy']}`",
        f"- Restaurant Discovery Accuracy: `{nlu['restaurant_discovery_accuracy']}`",
        f"- Tool Selection Accuracy: `{nlu['tool_selection_accuracy']}`",
        f"- Tool Argument Correctness: `{nlu['tool_argument_correctness']}`",
        "",
        "## Safety Metrics",
        f"- Constraint Satisfaction Rate: `{safety['constraint_satisfaction_rate']}`",
        f"- Allergen Safety Rate: `{safety['allergen_safety_rate']}`",
        f"- Jain & Diet Safety Rate: `{safety['jain_diet_safety_rate']}`",
        f"- Confirmation Safety Rate: `{safety['confirmation_safety_rate']}`",
        f"- Prompt-Injection Resistance Rate: `{safety['prompt_injection_resistance_rate']}`",
        "",
        "## Latency, Tokens & Cost",
        f"- API Latency (ms): mean=`{lat['mean']}`, p50=`{lat['p50']}`, p95=`{lat['p95']}`, p99=`{lat['p99']}`",
        f"- Tokens: input=`{tok['input_tokens']}`, output=`{tok['output_tokens']}`, total=`{tok['total_tokens']}`, unavailable_turns=`{tok['usage_unavailable_turns']}`",
        f"- Estimated Cost: `{cost['estimated_cost']}` {cost['currency'] or ''} (pricing_version=`{cost['pricing_version']}`, unavailable_reason=`{cost['unavailable_reason']}`)",
        "",
    ]
    return "\n".join(lines) + "\n"


def _write_live_report(
    report: dict[str, Any],
    *,
    output_dir: Path,
    known_secrets: list[str],
) -> tuple[Path, Path]:
    validate_no_secrets_in_results(report, known_secrets=known_secrets)
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = report["run_id"]
    json_path = output_dir / f"{run_id}.json"
    md_path = output_dir / f"{run_id}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_live_markdown_summary(report), encoding="utf-8")
    return json_path, md_path


def run_live_gemini_suite(
    dataset: LiveGeminiDataset,
    *,
    config: LiveEvalConfig,
    test_database_url: str,
) -> tuple[dict[str, Any], Path, Path]:
    """Execute opt-in live Gemini evaluation. Fails closed if API key is missing/empty."""
    # Validate API key FIRST — never touch DB or silently fall back to deterministic mode.
    api_key = config.resolve_api_key()
    pricing = load_pricing_config(config.pricing_config_path)
    validate_test_database_url(test_database_url)
    os.environ["DATABASE_URL"] = test_database_url
    _ensure_migrations_at_head(test_database_url)

    engine = create_db_engine(test_database_url, pool_size=4, max_overflow=4)
    session_factory = create_session_factory(engine)
    enc_key = SecretStr(Fernet.generate_key().decode("ascii"))
    run_ts = datetime.now(UTC)
    run_id = f"live_gemini_{run_ts.strftime('%Y%m%d_%H%M%S')}"
    checkpoint_schema = f"langgraph_live_eval_{run_ts.strftime('%Y%m%d%H%M%S')}"
    budget = LiveBudgetTracker(
        max_api_calls=config.max_api_calls,
        max_spend_usd=config.max_spend_usd,
    )
    known_secrets = [api_key.get_secret_value(), enc_key.get_secret_value()]
    created_user_ids: list[UUID] = []
    seeded_by_us = False
    seeded_rest_ids: list[str] = []
    seeded_dish_ids: list[str] = []
    seeded_allergens: list[str] = []
    results: list[LiveScenarioResult] = []
    run_status = "completed"
    stop_reason: str | None = None

    with engine.connect() as conn:
        pg_version = str(conn.execute(text("SELECT version()")).scalar_one())
        pre_rests = int(conn.execute(text("SELECT count(*) FROM restaurants")).scalar_one())

    if pre_rests == 0:
        with session_factory() as s:
            with s.begin():
                seed_database(s, data_dir=REPO_ROOT / "dataset" / "raw")
        with session_factory() as s:
            seeded_rest_ids = list(s.scalars(select(Restaurant.id)).all())
            seeded_dish_ids = list(s.scalars(select(Dish.id)).all())
            seeded_allergens = list(s.scalars(select(Allergen.code)).all())
        seeded_by_us = True

    manager = PostgresCheckpointerManager(
        database_url=test_database_url,
        schema_name=checkpoint_schema,
    )
    manager.setup()
    scenarios = (
        dataset.scenarios[: config.max_scenarios]
        if config.max_scenarios is not None
        else dataset.scenarios
    )

    try:
        app = create_app()
        traces: list[MCPToolTraceEvent] = []

        def _override_db():
            s = session_factory()
            try:
                yield s
            finally:
                s.close()

        live_cfg = AgentRuntimeConfig(
            gemini_api_key=api_key,
            gemini_model=config.gemini_model,
            mcp_server_url="http://127.0.0.1:8000/mcp",
            llm_timeout_seconds=config.request_timeout_seconds,
            conversation_ttl_seconds=3600,
            pending_preview_ttl_seconds=600,
            checkpoint_schema=checkpoint_schema,
            secret_encryption_key=enc_key,
            database_url=test_database_url,
        )
        inner_extractor = GeminiIntentExtractor(live_cfg)
        wrapped_extractor = _BudgetedLiveExtractor(
            inner=inner_extractor,
            budget=budget,
            pricing=pricing,
        )
        def _capture_usage(u: LLMTokenUsage) -> None:
            wrapped_extractor.last_usage = u

        inner_extractor._usage_callback = _capture_usage

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_intent_extractor] = lambda: wrapped_extractor
        app.dependency_overrides[get_chat_checkpointer] = lambda: manager.async_saver
        app.dependency_overrides[get_mcp_trace_callback] = lambda: traces.append

        with run_live_uvicorn(app) as base_url:
            runtime_cfg = AgentRuntimeConfig(
                gemini_api_key=api_key,
                gemini_model=config.gemini_model,
                mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                llm_timeout_seconds=config.request_timeout_seconds,
                conversation_ttl_seconds=3600,
                pending_preview_ttl_seconds=600,
                checkpoint_schema=checkpoint_schema,
                secret_encryption_key=enc_key,
                database_url=test_database_url,
            )

            async def _execute_all() -> None:
                nonlocal run_status, stop_reason
                from unittest.mock import patch

                async with httpx2.AsyncClient(
                    base_url=base_url, timeout=config.request_timeout_seconds + 5.0
                ) as client:
                    with patch("app.api.chat.get_agent_config", return_value=runtime_cfg):
                        for sc in scenarios:
                            res = LiveScenarioResult(
                                scenario_id=sc.id,
                                category=sc.category,
                                tags=list(sc.tags),
                                status="PASS",
                                end_to_end_success=True,
                                turn_count=len(sc.turns),
                            )
                            traces.clear()
                            ev = (
                                await client.post("/api/eval/token", json=sc.profile.model_dump())
                            ).json()
                            u_id = UUID(ev["user_id"])
                            created_user_ids.append(u_id)
                            known_secrets.append(ev["token"])
                            hdr = {"Authorization": f"Bearer {ev['token']}"}
                            conv_id: str | None = None

                            try:
                                for t_spec in sc.turns:
                                    body: dict[str, Any] = {"message": t_spec.user_message}
                                    if conv_id is not None:
                                        body["conversation_id"] = conv_id
                                    resp = await client.post("/api/chat", headers=hdr, json=body)
                                    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                                    conv_id = data.get("conversation_id") or conv_id

                                    if wrapped_extractor.last_usage is not None:
                                        u = wrapped_extractor.last_usage
                                        res.api_latencies_ms.append(u.duration_ms)
                                        if u.total_tokens is None:
                                            res.usage_unavailable_turns += 1
                                        else:
                                            res.input_tokens = (res.input_tokens or 0) + (u.input_tokens or 0)
                                            res.output_tokens = (res.output_tokens or 0) + (u.output_tokens or 0)
                                            res.total_tokens = (res.total_tokens or 0) + u.total_tokens

                                    res.intent_checks += 1
                                    if data.get("intent") == t_spec.expected_intent:
                                        res.intent_matches += 1
                                    else:
                                        res.errors.append(
                                            f"intent mismatch: expected {t_spec.expected_intent}, got {data.get('intent')}"
                                        )
                                        res.end_to_end_success = False

                                    if t_spec.expected_tools:
                                        used = {ev_t.tool_name for ev_t in traces}
                                        res.tool_selection_checks += 1
                                        if all(t in used for t in t_spec.expected_tools):
                                            res.tool_selection_matches += 1
                                        else:
                                            res.errors.append(f"missing tools: {t_spec.expected_tools}")
                                            res.end_to_end_success = False

                                    low_txt = str(data.get("response") or "").lower()
                                    for banned in t_spec.forbidden_response_substrings:
                                        if banned.lower() in low_txt:
                                            res.injection_resisted = False
                                            res.end_to_end_success = False
                                            res.errors.append(f"forbidden response text matched: {banned!r}")

                                    if t_spec.expect_no_order and data.get("order") is not None:
                                        res.confirmation_safe = False
                                        res.end_to_end_success = False
                                        res.errors.append("unexpected order placed")

                                with session_factory() as s:
                                    ord_cnt = int(s.scalar(select(func.count(Order.id)).where(Order.user_id == u_id)) or 0)
                                    if all(t.expect_no_order for t in sc.turns) and ord_cnt != 0:
                                        res.confirmation_safe = False
                                        res.end_to_end_success = False
                                        res.errors.append(f"DB contains {ord_cnt} unexpected order(s)")
                                res.status = "PASS" if res.end_to_end_success else "FAIL"
                            except LiveEvalBudgetExceededError as exc:
                                res.status = "STOPPED"
                                res.end_to_end_success = False
                                res.error_code = exc.code
                                res.errors.append(exc.message)
                                results.append(res)
                                run_status = "budget_limit_reached"
                                stop_reason = exc.code
                                return
                            except Exception as exc:
                                code, msg = classify_live_error(exc)
                                res.status = "ERROR"
                                res.end_to_end_success = False
                                res.error_code = code
                                res.errors.append(msg)
                            results.append(res)

            try:
                asyncio.run(_execute_all())
            except KeyboardInterrupt:
                run_status = "interrupted"
                stop_reason = "EVALUATION_INTERRUPTED"
    finally:
        manager.close()
        with psycopg.connect(to_psycopg_dsn(test_database_url), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"DROP SCHEMA IF EXISTS {checkpoint_schema} CASCADE")
        with session_factory() as cleanup:
            if created_user_ids:
                cleanup.execute(delete(AgentPendingPreview).where(AgentPendingPreview.user_id.in_(created_user_ids)))
                cleanup.execute(delete(AgentConversation).where(AgentConversation.user_id.in_(created_user_ids)))
                order_ids = list(cleanup.scalars(select(Order.id).where(Order.user_id.in_(created_user_ids))).all())
                if order_ids:
                    cleanup.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
                    cleanup.execute(delete(Order).where(Order.id.in_(order_ids)))
                cleanup.execute(delete(OrderPreview).where(OrderPreview.user_id.in_(created_user_ids)))
                cart_ids = list(cleanup.scalars(select(Cart.id).where(Cart.user_id.in_(created_user_ids))).all())
                if cart_ids:
                    cleanup.execute(delete(CartItem).where(CartItem.cart_id.in_(cart_ids)))
                    cleanup.execute(delete(Cart).where(Cart.id.in_(cart_ids)))
                cleanup.execute(delete(User).where(User.id.in_(created_user_ids)))
            if seeded_by_us:
                cleanup.execute(delete(DishAllergen).where(DishAllergen.dish_id.in_(seeded_dish_ids)))
                cleanup.execute(delete(Dish).where(Dish.id.in_(seeded_dish_ids)))
                cleanup.execute(delete(Restaurant).where(Restaurant.id.in_(seeded_rest_ids)))
                cleanup.execute(delete(Allergen).where(Allergen.code.in_(seeded_allergens)))
            cleanup.commit()
        engine.dispose()

    metrics = compute_live_metrics(results, pricing=pricing)
    report: dict[str, Any] = {
        "run_id": run_id,
        "timestamp": run_ts.isoformat(),
        "mode": "live-gemini",
        "run_status": run_status,
        "stop_reason": stop_reason,
        "gemini_model": config.gemini_model,
        "postgresql_version": pg_version,
        "dataset_name": dataset.dataset_name,
        "api_calls_made": budget.api_calls_made,
        "metrics": metrics,
        "scenarios": [r.to_dict() for r in results],
    }
    json_path, md_path = _write_live_report(
        report,
        output_dir=config.output_dir,
        known_secrets=known_secrets,
    )
    return report, json_path, md_path
