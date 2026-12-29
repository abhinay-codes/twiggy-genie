"""Consolidated tests for Batch 2 final completion (Tasks 1–6: tracing, metrics, Redis, DB, MCP, GAP-007/013)."""

from __future__ import annotations

import asyncio
import logging
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import anyio
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, text

from app.agent.config import AgentRuntimeConfig
from app.agent.graph import build_discovery_graph
from app.agent.intent import ExtractedIntent
from app.agent.llm import GeminiIntentExtractor
from app.agent.mcp_client import AuthenticatedMCPClient
from app.agent.persistence import PostgresCheckpointerManager
from app.agent.state import build_initial_state
from app.core.config import Settings, get_settings
from app.core.database import attach_slow_query_logging, create_db_engine
from app.core.middleware import (
    RateLimitBackendError,
    RateLimitMiddleware,
    RedisRateLimiter,
    resolve_client_ip,
)
from app.core.observability import (
    MetricsRegistry,
    get_request_id,
    reset_request_id,
    set_metrics_registry,
    set_request_id,
)
from app.main import create_app
from app.mcp.auth import MCPBearerAuthMiddleware
from app.mcp.context import MCPRequestContext, reset_mcp_context, set_mcp_context
from app.mcp.tools.common import run_with_tool_session
from app.schemas.auth import AuthenticatedUser
from app.services import order_service
from datetime import UTC, datetime, timedelta
from langchain_core.messages import HumanMessage

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit",
    )
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


# ---------------------------------------------------------------------------
# 1. Request-ID propagation across MCP client -> MCP auth -> tool worker thread
# ---------------------------------------------------------------------------


def test_request_id_propagates_from_mcp_client_to_server_tool_worker() -> None:
    captured_headers: list[tuple[bytes, bytes]] = []
    seen_worker_req_id: dict[str, str | None] = {}

    async def _run() -> None:
        # 1. Verify AuthenticatedMCPClient attaches current X-Request-ID on outbound httpx2 client
        captured_client_headers: dict[str, str] = {}

        class _FakeAsyncClient:
            def __init__(self, *, headers, **_kw):
                captured_client_headers.update(headers)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return None

        tok = set_request_id("e2e-trace-abc123")
        try:
            client = AuthenticatedMCPClient(
                bearer_token="tg_fake_tok",
                mcp_server_url="http://127.0.0.1:8000/mcp",
            )
            fake_session = AsyncMock()
            fake_session.initialize = AsyncMock(return_value=None)

            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def _fake_stream(*_a, **_kw):
                yield (object(), object())

            @asynccontextmanager
            async def _fake_sess(*_a, **_kw):
                yield fake_session

            with (
                patch("app.agent.mcp_client.httpx2.AsyncClient", _FakeAsyncClient),
                patch("app.agent.mcp_client.streamable_http_client", _fake_stream),
                patch("app.agent.mcp_client.ClientSession", _fake_sess),
            ):
                await client.connect()
                await client.close()
        finally:
            reset_request_id(tok)

        assert captured_client_headers["X-Request-ID"] == "e2e-trace-abc123"
        assert "Bearer tg_fake_tok" in captured_client_headers["Authorization"]

        # 2. Verify MCPBearerAuthMiddleware propagates X-Request-ID into MCPRequestContext & response
        fake_auth_user = AuthenticatedUser(
            user_id=uuid4(),
            token_id=uuid4(),
            role="eval_user",
            is_eval_user=True,
            token_scope="eval",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

        async def _inner_app(scope, _receive, send):
            seen_worker_req_id["outer"] = get_request_id()
            from app.mcp.context import get_mcp_context

            ctx = get_mcp_context()
            seen_worker_req_id["ctx"] = ctx.request_id
            # Confirm run_with_tool_session propagates request_id into AnyIO worker thread
            seen_worker_req_id["worker"] = await run_with_tool_session(
                lambda _s, _c: get_request_id(),
                tool_name="view_cart",
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": b"{}"})

        from contextlib import contextmanager

        @contextmanager
        def _fake_provider():
            yield MagicMock()

        mw = MCPBearerAuthMiddleware(_inner_app, session_provider=_fake_provider)
        sent_messages: list[dict] = []

        async def _send(msg):
            sent_messages.append(msg)

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "headers": [
                (b"authorization", b"Bearer tg_valid"),
                (b"x-request-id", b"e2e-trace-abc123"),
            ],
        }
        with patch("app.mcp.auth.verify_mcp_bearer_token", return_value=fake_auth_user):
            await mw(scope, AsyncMock(), _send)

        assert seen_worker_req_id == {
            "outer": "e2e-trace-abc123",
            "ctx": "e2e-trace-abc123",
            "worker": "e2e-trace-abc123",
        }
        resp_headers = dict(sent_messages[0]["headers"])
        assert resp_headers[b"x-request-id"] == b"e2e-trace-abc123"
        assert get_request_id() is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Extended bounded metrics & Prometheus exposition
# ---------------------------------------------------------------------------


def test_extended_metrics_bounded_labels_and_prometheus_output() -> None:
    reg = MetricsRegistry()
    reg.record_chat_request(outcome="ok", duration_seconds=0.12)
    reg.record_chat_request(outcome="unknown-user-value", duration_seconds=0.05)
    reg.record_llm_call(
        status="ok",
        duration_seconds=0.4,
        input_tokens=120,
        output_tokens=30,
        total_tokens=150,
    )
    reg.record_mcp_tool_call(
        side="server",
        tool_name="search_restaurants",
        outcome="ok",
        duration_seconds=0.02,
        retried=True,
    )
    reg.record_mcp_tool_call(
        side="client",
        tool_name="spoofed-tool-id",
        outcome="error",
        duration_seconds=0.03,
    )
    reg.record_rate_limit_event(bucket="chat", outcome="limited")
    reg.record_db_slow_query(operation="SELECT")
    reg.record_agent_node(node_name="classify_request", duration_seconds=0.25, ok=False)
    reg.record_timeout(component="chat")

    out = reg.render_prometheus()
    assert 'twiggy_chat_requests_total{outcome="ok"} 1' in out
    assert 'twiggy_chat_requests_total{outcome="error"} 1' in out
    assert 'twiggy_llm_tokens_total{kind="total"} 150' in out
    assert 'twiggy_mcp_tool_calls_total{side="server",tool="search_restaurants",outcome="ok"} 1' in out
    assert 'twiggy_mcp_tool_calls_total{side="client",tool="other",outcome="error"} 1' in out
    assert 'twiggy_mcp_retries_total{tool="search_restaurants"} 1' in out
    assert 'twiggy_rate_limit_events_total{bucket="chat",outcome="limited"} 1' in out
    assert 'twiggy_db_slow_queries_total{operation="SELECT"} 1' in out
    assert 'twiggy_agent_node_errors_total{node="classify_request"} 1' in out
    assert 'twiggy_timeouts_total{component="chat"} 1' in out
    assert "spoofed-tool-id" not in out
    assert "unknown-user-value" not in out


# ---------------------------------------------------------------------------
# 3. Redis non-blocking offload, ping/readiness & trusted proxy IP resolution
# ---------------------------------------------------------------------------


def test_trusted_proxy_ip_resolution_never_trusts_spoofed_xff() -> None:
    scope = {
        "client": ("10.0.0.1", 12345),
        "headers": [(b"x-forwarded-for", b"1.2.3.4, 203.0.113.9, 172.19.0.1")],
    }
    assert resolve_client_ip(scope, trusted_proxy_hops=0) == "10.0.0.1"
    assert resolve_client_ip(scope, trusted_proxy_hops=1) == "172.19.0.1"
    assert resolve_client_ip(scope, trusted_proxy_hops=2) == "203.0.113.9"
    # Even oversized hop count clamps safely within chain
    assert resolve_client_ip(scope, trusted_proxy_hops=10) == "1.2.3.4"


def test_rate_limit_middleware_offloads_slow_redis_without_blocking_event_loop() -> None:
    class _SlowLimiter:
        def check(self, *, bucket: str, client_key: str, limit: int) -> tuple[bool, int]:
            time.sleep(0.15)
            return True, 0

    app = FastAPI()

    @app.post("/api/chat")
    async def _chat():
        return {"ok": True}

    @app.get("/health")
    async def _health():
        return {"ok": True}

    app.add_middleware(
        RateLimitMiddleware,
        limiter=_SlowLimiter(),
        limits={"chat": 10},
        fail_closed=True,
    )

    async def _run_concurrent() -> tuple[int, float]:
        import httpx2

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            chat_task = asyncio.create_task(client.post("/api/chat"))
            await asyncio.sleep(0.02)
            t0 = time.perf_counter()
            health_resp = await client.get("/health")
            health_ms = (time.perf_counter() - t0) * 1000.0
            chat_resp = await chat_task
            assert chat_resp.status_code == 200
            return health_resp.status_code, health_ms

    status_code, health_ms = asyncio.run(_run_concurrent())
    assert status_code == 200
    # /health must finish well before the 150ms slow Redis call completes!
    assert health_ms < 100.0


def test_ready_endpoint_checks_redis_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    class _PingClient:
        def __init__(self, ok: bool) -> None:
            self._ok = ok

        def register_script(self, _lua: str):
            return lambda **_kw: [1, 0]

        def ping(self) -> bool:
            if not self._ok:
                raise ConnectionError("redis://:SECRET@redis:6379/0 down")
            return True

    monkeypatch.setenv("RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setenv("RATE_LIMIT_REDIS_URL", "redis://:SECRET@redis:6379/0")
    get_settings.cache_clear()
    try:
        with patch("app.main.RedisRateLimiter") as mock_rl:
            ok_limiter = RedisRateLimiter(client=_PingClient(True))
            mock_rl.return_value = ok_limiter
            app = create_app()
            with patch("app.main.check_database_connection", return_value=True):
                r_ok = TestClient(app).get("/ready")
            assert r_ok.status_code == 200
            assert r_ok.json() == {"status": "ready", "database": "ok", "redis": "ok"}

            bad_limiter = RedisRateLimiter(client=_PingClient(False))
            app.state.rate_limiter = bad_limiter
            with patch("app.main.check_database_connection", return_value=True):
                r_bad = TestClient(app).get("/ready")
            assert r_bad.status_code == 503
            assert r_bad.json() == {
                "status": "not_ready",
                "database": "ok",
                "redis": "unavailable",
            }
            assert "SECRET" not in r_bad.text
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 4. DB settings, checkpointer pool sizing & slow-query parameter redaction
# ---------------------------------------------------------------------------


def test_db_timeout_and_checkpointer_pool_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_settings(
        monkeypatch,
        DB_CONNECT_TIMEOUT_SECONDS="7",
        DB_STATEMENT_TIMEOUT_MS="15000",
        DB_SLOW_QUERY_THRESHOLD_MS="120.5",
        CHECKPOINTER_POOL_MIN_SIZE="2",
        CHECKPOINTER_POOL_MAX_SIZE="6",
        TRUSTED_PROXY_HOPS="1",
    )
    assert cfg.db_connect_timeout_seconds == 7
    assert cfg.db_statement_timeout_ms == 15000
    assert cfg.db_slow_query_threshold_ms == 120.5
    assert cfg.checkpointer_pool_min_size == 2
    assert cfg.checkpointer_pool_max_size == 6
    assert cfg.trusted_proxy_hops == 1

    with monkeypatch.context() as mp:
        with pytest.raises(ValidationError, match="CHECKPOINTER_POOL_MAX_SIZE"):
            _make_settings(
                mp,
                CHECKPOINTER_POOL_MIN_SIZE="5",
                CHECKPOINTER_POOL_MAX_SIZE="2",
            )

    mgr = PostgresCheckpointerManager(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test",
        min_size=2,
        max_size=5,
    )
    assert mgr._min_size == 2
    assert mgr._max_size == 5


def test_slow_query_hook_never_logs_bound_parameters(caplog) -> None:
    reg = MetricsRegistry()
    set_metrics_registry(reg)
    engine = create_engine("sqlite:///:memory:")
    attach_slow_query_logging(engine, threshold_ms=0.0)
    with caplog.at_level(logging.WARNING):
        with engine.connect() as conn:
            conn.execute(
                text("SELECT :email AS e, :secret AS s"),
                {"email": "hidden@example.com", "secret": "SUPER_SECRET_PARAM"},
            )
    assert "hidden@example.com" not in caplog.text
    assert "SUPER_SECRET_PARAM" not in caplog.text
    assert 'twiggy_db_slow_queries_total{operation="SELECT"} 1' in reg.render_prometheus()
    engine.dispose()


# ---------------------------------------------------------------------------
# 5. GAP-007 HMAC key redesign & rotation + GAP-013 pre-mutation vault guard
# ---------------------------------------------------------------------------


def test_gap007_high_value_hmac_secret_rotation_and_prod_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_v1 = "S" * 40
    secret_v2 = "N" * 40
    preview_id = uuid4()
    confirm_tok = "tok_preview_abc123"
    amount = Decimal("2500.00")

    # Prod without HIGH_VALUE_HMAC_SECRET MUST fail closed
    prod_missing = _make_settings(monkeypatch, APP_ENV="production")
    with pytest.raises(RuntimeError, match="HIGH_VALUE_HMAC_SECRET"):
        order_service.compute_high_value_token(
            confirmation_token=confirm_tok,
            preview_id=preview_id,
            total_amount=amount,
            settings=prod_missing,
        )

    # Short secret rejected
    with pytest.raises(ValidationError, match="at least 32"):
        _make_settings(monkeypatch, HIGH_VALUE_HMAC_SECRET="too-short")

    # Issue token under v1, rotate to v2 with previous=v1 -> still verifies, forged fails
    cfg_v1 = _make_settings(
        monkeypatch, APP_ENV="production", HIGH_VALUE_HMAC_SECRET=secret_v1
    )
    tok_v1 = order_service.compute_high_value_token(
        confirmation_token=confirm_tok,
        preview_id=preview_id,
        total_amount=amount,
        settings=cfg_v1,
    )
    cfg_rot = _make_settings(
        monkeypatch,
        APP_ENV="production",
        HIGH_VALUE_HMAC_SECRET=secret_v2,
        HIGH_VALUE_HMAC_PREVIOUS_SECRET=secret_v1,
    )
    assert order_service.verify_high_value_token(
        confirmation_token=confirm_tok,
        preview_id=preview_id,
        total_amount=amount,
        candidate=tok_v1,
        settings=cfg_rot,
    ) is True
    # After dropping previous secret, v1 token is rejected
    monkeypatch.delenv("HIGH_VALUE_HMAC_PREVIOUS_SECRET", raising=False)
    cfg_v2_only = _make_settings(
        monkeypatch, APP_ENV="production", HIGH_VALUE_HMAC_SECRET=secret_v2
    )
    assert order_service.verify_high_value_token(
        confirmation_token=confirm_tok,
        preview_id=preview_id,
        total_amount=amount,
        candidate=tok_v1,
        settings=cfg_v2_only,
    ) is False


def test_gap013_add_to_cart_blocked_while_preview_leased() -> None:
    class _Extractor:
        async def extract_intent(self, *_a, **_kw):
            return ExtractedIntent(intent="add_to_cart", dish_id="D1", quantity=1)

    fake_mcp = AsyncMock()
    from contextlib import contextmanager

    @contextmanager
    def _provider():
        yield MagicMock()

    graph = build_discovery_graph()
    state = build_initial_state(
        user_id=uuid4(),
        conversation_id=uuid4(),
        messages=[HumanMessage(content="add dosa")],
    )
    state["menu_results"] = [
        {"id": "D1", "restaurant_id": "R1", "name": "Dosa", "veg_type": "veg", "jain_friendly": True, "allergens": [], "price": 100.0}
    ]
    cfg = {
        "configurable": {
            "bearer_token": "tok",
            "intent_extractor": _Extractor(),
            "mcp_client_factory": lambda **_kw: fake_mcp,
            "db_session_provider": _provider,
            "_turn_scratch": {},
        }
    }
    with patch("app.agent.graph.get_latest_pending_preview", return_value=SimpleNamespace(status="leased")):
        out = asyncio.run(graph.ainvoke(state, config=cfg))
    assert out["workflow_status"] == "awaiting_reconciliation"
    fake_mcp.__aenter__.assert_not_called()


# ---------------------------------------------------------------------------
# 6. Production compose includes new Batch 2 reliability/security settings
# ---------------------------------------------------------------------------


def test_prod_compose_exposes_batch2_settings() -> None:
    prod = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    env = prod["services"]["backend"]["environment"]
    for key in (
        "AGENT_TURN_TIMEOUT_SECONDS",
        "LOG_LEVEL",
        "LOG_FORMAT",
        "METRICS_ENABLED",
        "TRUSTED_PROXY_HOPS",
        "DB_CONNECT_TIMEOUT_SECONDS",
        "DB_STATEMENT_TIMEOUT_MS",
        "DB_SLOW_QUERY_THRESHOLD_MS",
        "CHECKPOINTER_POOL_MIN_SIZE",
        "CHECKPOINTER_POOL_MAX_SIZE",
        "HIGH_VALUE_HMAC_SECRET",
        "HIGH_VALUE_HMAC_PREVIOUS_SECRET",
    ):
        assert key in env, f"Missing {key} in docker-compose.prod.yml"
    assert env["METRICS_ENABLED"] == "${METRICS_ENABLED:-false}"
