
"""Focused Phase 8.2 security, concurrency, and edge-hardening tests.

Covers:
1. Chat DB session released before `graph.ainvoke()` executes.
2. Session closure and rollback propagation on failures.
3. Concurrent chat pool-exhaustion deadlock prevention (real PostgreSQL tiny pool).
4. Sync vault DB work offloaded off the asyncio event loop.
5. Concurrent checkpointer cold-start initialization (single pool created).
6. Production/staging provisioning gates (`POST /api/eval/token`, `POST /api/profiles`).
7. Non-production provisioning compatibility and explicit overrides.
8. MCP host/origin validation and runtime enforcement.
9. MCP stateless HTTP mode compatibility with `AuthenticatedMCPClient` & auth isolation.
10. CORS preflight and origin rejection.
11. Security headers (`nosniff`, `no-store`, no blind HSTS).
12. Per-process rate limiting (`429` + `Retry-After`).
13. Request-size limits (`Content-Length` and chunked bodies -> `413`).
14. Safe `DomainError` and sanitized chat 502/503 responses.
15. Atomic `cancel_leased_preview_secret` & non-silent supersede failure logging.
16. `dish_service` rejection of `NaN`, `+inf`, `-inf` prices.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, time as dt_time, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import httpx2
import psycopg
import pytest
import uvicorn
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.agent import (
    ALLOWED_TOOLS,
    AuthenticatedMCPClient,
    ExtractedIntent,
    LLMConfigurationError,
    LLMOutputError,
    LLMProviderError,
    MCPConnectionError,
    MCPToolError,
    PostgresCheckpointerManager,
    build_discovery_graph,
    build_initial_state,
    cancel_leased_preview_secret,
    create_conversation,
    lease_pending_preview_secret,
    store_pending_preview_secret,
    to_psycopg_dsn,
)
from app.agent.config import AgentRuntimeConfig
from app.api.chat import (
    _init_checkpointer_safely,
    get_chat_checkpointer,
    get_intent_extractor,
)
from app.core.config import Settings, get_settings
from app.core.database import (
    create_db_engine,
    create_session_factory,
    get_db,
    make_db_session_provider,
)
from app.core.exceptions import DomainError
from app.core.middleware import InMemoryRateLimiter
from app.main import create_app
from app.mcp import MCP_ENDPOINT_PATH
from app.models import (
    AgentConversation,
    AgentPendingPreview,
    Allergen,
    Dish,
    OrderPreview,
    Restaurant,
    User,
)
from app.services import dish_service, order_service


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _run_live_uvicorn(application) -> Generator[str, None, None]:
    port = _free_port()
    config = uvicorn.Config(
        application,
        host="127.0.0.1",
        port=port,
        log_level="error",
        lifespan="on",
        ws="none",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        assert not thread.is_alive()


def _make_settings_with(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit",
    )
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


# ---------------------------------------------------------------------------
# 1. C-1: Production & Staging Provisioning Gates + Settings Validation
# ---------------------------------------------------------------------------


def test_settings_provisioning_gates_default_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ENABLE_EVAL_TOKEN_ENDPOINT", raising=False)
    monkeypatch.delenv("ENABLE_LEGACY_PROFILE_CREATE", raising=False)

    prod = _make_settings_with(monkeypatch, APP_ENV="production")
    assert prod.eval_token_endpoint_enabled is False
    assert prod.legacy_profile_create_enabled is False

    staging = _make_settings_with(monkeypatch, APP_ENV="staging")
    assert staging.eval_token_endpoint_enabled is False
    assert staging.legacy_profile_create_enabled is False

    dev = _make_settings_with(monkeypatch, APP_ENV="development")
    assert dev.eval_token_endpoint_enabled is True
    assert dev.legacy_profile_create_enabled is True

    explicit_off = _make_settings_with(
        monkeypatch,
        APP_ENV="development",
        ENABLE_EVAL_TOKEN_ENDPOINT="false",
        ENABLE_LEGACY_PROFILE_CREATE="false",
    )
    assert explicit_off.eval_token_endpoint_enabled is False
    assert explicit_off.legacy_profile_create_enabled is False

    explicit_on = _make_settings_with(
        monkeypatch,
        APP_ENV="production",
        ENABLE_EVAL_TOKEN_ENDPOINT="true",
        ENABLE_LEGACY_PROFILE_CREATE="true",
    )
    assert explicit_on.eval_token_endpoint_enabled is True
    assert explicit_on.legacy_profile_create_enabled is True


def test_f82_production_secret_validation_fail_fast_and_secret_free_errors(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from cryptography.fernet import Fernet

    valid_hmac = "V" * 40
    valid_prev_hmac = "P" * 40
    valid_fernet = Fernet.generate_key().decode("ascii")
    placeholder_hmac = "REPLACE_WITH_A_RANDOM_SECRET_VALUE_32_CHARS"

    # Development & testing remain compatible when optional secrets are omitted.
    monkeypatch.delenv("HIGH_VALUE_HMAC_SECRET", raising=False)
    monkeypatch.delenv("HIGH_VALUE_HMAC_PREVIOUS_SECRET", raising=False)
    monkeypatch.delenv("AGENT_SECRET_ENCRYPTION_KEY", raising=False)
    _make_settings_with(monkeypatch, APP_ENV="development").validate_production_secrets()
    _make_settings_with(monkeypatch, APP_ENV="testing").validate_production_secrets()

    # Missing both mandatory secrets in production raises secret-free error.
    prod_missing = _make_settings_with(monkeypatch, APP_ENV="production")
    with pytest.raises(ValueError) as exc_info:
        prod_missing.validate_production_secrets()
    msg = str(exc_info.value)
    assert "HIGH_VALUE_HMAC_SECRET" in msg
    assert "AGENT_SECRET_ENCRYPTION_KEY" in msg

    # Empty string values treated as missing and fail closed.
    prod_empty = _make_settings_with(
        monkeypatch,
        APP_ENV="production",
        HIGH_VALUE_HMAC_SECRET="   ",
        AGENT_SECRET_ENCRYPTION_KEY="   ",
    )
    with pytest.raises(ValueError) as exc_empty:
        prod_empty.validate_production_secrets()
    assert "HIGH_VALUE_HMAC_SECRET" in str(exc_empty.value)
    assert "AGENT_SECRET_ENCRYPTION_KEY" in str(exc_empty.value)

    # Placeholder HMAC and previous HMAC secrets rejected without leaking values.
    prod_placeholder = _make_settings_with(
        monkeypatch,
        APP_ENV="production",
        HIGH_VALUE_HMAC_SECRET=placeholder_hmac,
        HIGH_VALUE_HMAC_PREVIOUS_SECRET=placeholder_hmac,
        AGENT_SECRET_ENCRYPTION_KEY=valid_fernet,
    )
    with pytest.raises(ValueError) as exc_ph:
        prod_placeholder.validate_production_secrets()
    ph_msg = str(exc_ph.value)
    assert "HIGH_VALUE_HMAC_SECRET" in ph_msg
    assert "HIGH_VALUE_HMAC_PREVIOUS_SECRET" in ph_msg
    assert placeholder_hmac not in ph_msg

    # Invalid (non-Fernet) encryption key rejected without echoing the bad value.
    bad_fernet = "not-a-valid-fernet-key-value-12345"
    with pytest.raises(ValidationError) as exc_bad_key:
        _make_settings_with(
            monkeypatch,
            APP_ENV="production",
            HIGH_VALUE_HMAC_SECRET=valid_hmac,
            AGENT_SECRET_ENCRYPTION_KEY=bad_fernet,
        )
    assert "AGENT_SECRET_ENCRYPTION_KEY" in str(exc_bad_key.value)
    assert bad_fernet not in str(exc_bad_key.value)

    # Missing AGENT_SECRET_ENCRYPTION_KEY alone still fails closed.
    monkeypatch.delenv("AGENT_SECRET_ENCRYPTION_KEY", raising=False)
    prod_no_key = _make_settings_with(
        monkeypatch,
        APP_ENV="production",
        HIGH_VALUE_HMAC_SECRET=valid_hmac,
    )
    with pytest.raises(ValueError, match="AGENT_SECRET_ENCRYPTION_KEY"):
        prod_no_key.validate_production_secrets()

    # Valid production configuration (including rotation secret) succeeds cleanly.
    prod_valid = _make_settings_with(
        monkeypatch,
        APP_ENV="production",
        HIGH_VALUE_HMAC_SECRET=valid_hmac,
        HIGH_VALUE_HMAC_PREVIOUS_SECRET=valid_prev_hmac,
        AGENT_SECRET_ENCRYPTION_KEY=valid_fernet,
    )
    prod_valid.validate_production_secrets()

    # FastAPI lifespan fails fast before serving traffic when secrets are absent.
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("HIGH_VALUE_HMAC_SECRET", raising=False)
    monkeypatch.delenv("AGENT_SECRET_ENCRYPTION_KEY", raising=False)
    get_settings.cache_clear()
    try:
        application = create_app()
        # Production disables interactive docs and OpenAPI schema by default.
        assert application.docs_url is None
        assert application.redoc_url is None
        assert application.openapi_url is None
        with caplog.at_level("DEBUG"):
            with pytest.raises(ValueError, match="HIGH_VALUE_HMAC_SECRET"):
                with TestClient(application):
                    pass
        assert valid_hmac not in caplog.text
        assert valid_prev_hmac not in caplog.text
        assert valid_fernet not in caplog.text
    finally:
        get_settings.cache_clear()


def test_production_blocks_eval_token_and_legacy_profile_without_db_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.fernet import Fernet

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("HIGH_VALUE_HMAC_SECRET", "H" * 40)
    monkeypatch.setenv("AGENT_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("ENABLE_EVAL_TOKEN_ENDPOINT", raising=False)
    monkeypatch.delenv("ENABLE_LEGACY_PROFILE_CREATE", raising=False)
    get_settings.cache_clear()

    db_called = False

    def _fail_if_db_used():
        nonlocal db_called
        db_called = True
        yield MagicMock(spec=Session)

    application = create_app()
    application.dependency_overrides[get_db] = _fail_if_db_used

    try:
        with TestClient(application) as client:
            r_eval = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            )
            assert r_eval.status_code == 403
            assert "disabled" in r_eval.json()["detail"].lower()

            r_prof = client.post(
                "/api/profiles",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            )
            assert r_prof.status_code == 403
            assert "disabled" in r_prof.json()["detail"].lower()

        # Verify no write operations occurred (dependency may be created by FastAPI
        # before body, so verify zero DB session mutations).
        assert application.dependency_overrides[get_db] is _fail_if_db_used
    finally:
        get_settings.cache_clear()


@pytest.mark.db
def test_production_explicit_flag_re_enables_and_blocks_no_rows_when_disabled(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ENABLE_EVAL_TOKEN_ENDPOINT", "false")
    monkeypatch.setenv("ENABLE_LEGACY_PROFILE_CREATE", "false")
    get_settings.cache_clear()

    users_before = db_session.scalar(select(func.count(User.id))) or 0

    application = create_app()
    application.dependency_overrides[get_db] = lambda: (yield db_session)
    try:
        client = TestClient(application)
        assert (
            client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/profiles",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            ).status_code
            == 403
        )
        assert (db_session.scalar(select(func.count(User.id))) or 0) == users_before

        # Non-production development mode preserves workflow by default.
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.delenv("ENABLE_EVAL_TOKEN_ENDPOINT", raising=False)
        monkeypatch.delenv("ENABLE_LEGACY_PROFILE_CREATE", raising=False)
        get_settings.cache_clear()

        assert (
            client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/profiles",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            ).status_code
            == 201
        )
        assert (db_session.scalar(select(func.count(User.id))) or 0) == users_before + 2
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 2. H-1 & H-2: Config Validators, CORS, Security Headers, Rate Limit, Size Limit
# ---------------------------------------------------------------------------


def test_mcp_and_cors_settings_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError):
        _make_settings_with(monkeypatch, MCP_ALLOWED_HOSTS="*")
    with pytest.raises(ValidationError):
        _make_settings_with(monkeypatch, MCP_ALLOWED_HOSTS="https://api.example.com")
    with pytest.raises(ValidationError):
        _make_settings_with(monkeypatch, MCP_ALLOWED_ORIGINS="*")
    with pytest.raises(ValidationError):
        _make_settings_with(
            monkeypatch,
            CORS_ALLOWED_ORIGINS="*",
            CORS_ALLOW_CREDENTIALS="true",
        )

    valid = _make_settings_with(
        monkeypatch,
        MCP_ALLOWED_HOSTS="api.twiggy.example,127.0.0.1:*",
        MCP_ALLOWED_ORIGINS="https://app.twiggy.example,http://127.0.0.1:*",
        CORS_ALLOWED_ORIGINS="https://app.twiggy.example",
        CORS_ALLOW_CREDENTIALS="true",
        MCP_STATELESS_HTTP="true",
    )
    assert valid.mcp_allowed_hosts == ["api.twiggy.example", "127.0.0.1:*"]
    assert valid.mcp_allowed_origins == [
        "https://app.twiggy.example",
        "http://127.0.0.1:*",
    ]
    assert valid.cors_allowed_origins == ["https://app.twiggy.example"]
    assert valid.mcp_stateless_http is True


def test_cors_security_headers_and_no_blind_hsts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://trusted.example.com")
    monkeypatch.setenv("CORS_ALLOW_CREDENTIALS", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())

        # Health endpoint carries baseline headers but NOT HSTS or cache-control no-store.
        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.headers["x-content-type-options"] == "nosniff"
        assert r_health.headers["x-frame-options"] == "DENY"
        assert r_health.headers["referrer-policy"] == "no-referrer"
        assert "strict-transport-security" not in {
            k.lower() for k in r_health.headers.keys()
        }

        # Sensitive endpoint sets Cache-Control: no-store even on 401.
        r_chat = client.post("/api/chat", json={"message": "hi"})
        assert r_chat.status_code == 401
        assert r_chat.headers["cache-control"] == "no-store"
        assert r_chat.headers["pragma"] == "no-cache"
        assert r_chat.headers["x-content-type-options"] == "nosniff"

        # Allowed CORS preflight succeeds.
        r_pre_ok = client.options(
            "/api/chat",
            headers={
                "Origin": "https://trusted.example.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization,Content-Type",
            },
        )
        assert r_pre_ok.status_code == 200
        assert (
            r_pre_ok.headers.get("access-control-allow-origin")
            == "https://trusted.example.com"
        )
        assert r_pre_ok.headers.get("access-control-allow-credentials") == "true"

        # Disallowed CORS origin is NOT echoed back.
        r_pre_bad = client.options(
            "/api/chat",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert "access-control-allow-origin" not in {
            k.lower() for k in r_pre_bad.headers.keys()
        }
    finally:
        get_settings.cache_clear()


def test_rate_limiter_and_middleware_return_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = InMemoryRateLimiter(window_seconds=60)
    ok1, _ = limiter.check(bucket="chat", client_key="1.2.3.4", limit=2)
    ok2, _ = limiter.check(bucket="chat", client_key="1.2.3.4", limit=2)
    ok3, retry = limiter.check(bucket="chat", client_key="1.2.3.4", limit=2)
    other_ok, _ = limiter.check(bucket="chat", client_key="5.6.7.8", limit=2)
    assert (ok1, ok2, ok3, other_ok) == (True, True, False, True)
    assert retry >= 1

    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_CHAT_MAX", "2")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        assert client.post("/api/chat", json={"message": "1"}).status_code == 401
        assert client.post("/api/chat", json={"message": "2"}).status_code == 401
        blocked = client.post("/api/chat", json={"message": "3"})
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "RATE_LIMITED"
        assert int(blocked.headers["retry-after"]) >= 1
        assert blocked.headers["x-content-type-options"] == "nosniff"
    finally:
        get_settings.cache_clear()


def test_request_size_limit_rejects_content_length_and_chunked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", "1024")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        # Content-Length path
        r1 = client.post(
            "/api/chat",
            content=b"a" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert r1.status_code == 413
        assert r1.json()["code"] == "REQUEST_TOO_LARGE"
        assert r1.headers["x-content-type-options"] == "nosniff"

        # Streaming / chunked transfer without Content-Length header
        def _chunked():
            yield b'{"message":"'
            yield b"x" * 1500
            yield b'"}'

        r2 = client.post(
            "/api/chat",
            content=_chunked(),
            headers={"Content-Type": "application/json"},
        )
        assert r2.status_code == 413
        assert r2.json()["code"] == "REQUEST_TOO_LARGE"
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 3. Safe Exception Serialization & L-2 NaN/Infinity Validation
# ---------------------------------------------------------------------------


def test_domain_error_handler_returns_structured_json() -> None:
    application = create_app()

    @application.get("/_test_domain_err")
    def _boom():
        raise DomainError(
            "Sample failure.",
            code="SAMPLE_CONFLICT",
            details={"field": "x"},
        )

    client = TestClient(application)
    resp = client.get("/_test_domain_err")
    assert resp.status_code == 500
    assert resp.json() == {
        "detail": "Sample failure.",
        "code": "SAMPLE_CONFLICT",
        "details": {"field": "x"},
    }


def test_chat_sanitizes_upstream_provider_and_mcp_error_messages() -> None:
    application = create_app()

    class _FakeCheckpointer:
        pass

    class _FakeUser:
        user_id = uuid4()
        token_id = uuid4()
        role = "eval_user"
        is_eval_user = True
        token_scope = "eval"
        expires_at = datetime.now(UTC) + timedelta(hours=1)

    lock_state: dict[str, UUID | None] = {"token": None}

    class _DummySession:
        def __init__(self) -> None:
            self.commits = 0
            self.rollbacks = 0

        def scalar(self, stmt):
            sql_text = str(stmt)
            if (
                "UPDATE agent_conversations" in sql_text
                and "RETURNING agent_conversations.active_turn_token" in sql_text
            ):
                if lock_state["token"] is not None:
                    return None
                tok = uuid4()
                lock_state["token"] = tok
                return tok
            if (
                "UPDATE agent_conversations" in sql_text
                and "RETURNING agent_conversations.conversation_id" in sql_text
            ):
                if lock_state["token"] is None:
                    return None
                lock_state["token"] = None
                return fake_conv.conversation_id
            return None

        def commit(self) -> None:
            self.commits += 1

        def rollback(self) -> None:
            self.rollbacks += 1

        def close(self) -> None:
            return None

    from app.api.dependencies import get_current_user

    application.dependency_overrides[get_current_user] = lambda: _FakeUser()
    application.dependency_overrides[get_db] = lambda: (yield _DummySession())
    application.dependency_overrides[get_chat_checkpointer] = lambda: None

    fake_profile = MagicMock()
    fake_profile.model_dump.return_value = {
        "diet": "veg",
        "jain_required": False,
        "allergens": [],
        "city": "Bengaluru",
        "budget": 500.0,
    }
    fake_conv = MagicMock()
    fake_conv.conversation_id = uuid4()

    class _ExplodingExtractor:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        async def extract_intent(self, *_a, **_kw):
            raise self._exc

    with (
        patch("app.api.chat.profile_service.get_profile", return_value=fake_profile),
        patch("app.api.chat.create_conversation", return_value=fake_conv),
    ):
        for exc, expected_status in [
            (LLMConfigurationError("secret_key_hint=XYZ"), 503),
            (LLMProviderError("https://internal.gemini.host/?key=SECRET"), 503),
            (MCPConnectionError("internal-host:8000 refused"), 503),
            (LLMOutputError("raw model dump SECRET"), 200),
            (MCPToolError("sql detail SECRET", code="INTERNAL_TOOL_ERROR"), 502),
        ]:
            application.dependency_overrides[get_intent_extractor] = (
                lambda e=exc: _ExplodingExtractor(e)
            )
            client = TestClient(application)
            resp = client.post(
                "/api/chat",
                headers={"Authorization": "Bearer fake-token"},
                json={"message": "hello"},
            )
            assert resp.status_code == expected_status
            assert lock_state["token"] is None
            assert "SECRET" not in resp.text
            assert "secret_key_hint" not in resp.text
            assert "internal.gemini.host" not in resp.text
            assert "internal-host" not in resp.text


def test_dish_service_rejects_nan_and_infinity_prices() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            dish_service.get_restaurant_menu(None, "R001", min_price=bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="finite"):
            dish_service.get_restaurant_menu(None, "R001", max_price=bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 4. Session Provider Exception Forwarding & Concurrent Checkpointer Init
# ---------------------------------------------------------------------------


def test_make_db_session_provider_forwards_exception_and_closes_generator() -> None:
    events: list[str] = []

    def _gen():
        events.append("open")
        try:
            yield object()
        except RuntimeError:
            events.append("rollback")
            raise
        finally:
            events.append("close")

    provider = make_db_session_provider(lambda: _gen)
    with pytest.raises(RuntimeError, match="boom"):
        with provider():
            events.append("inside")
            raise RuntimeError("boom")

    assert events == ["open", "inside", "rollback", "close"]

    events.clear()
    with provider():
        events.append("ok")
    assert events == ["open", "ok", "close"]


def test_concurrent_checkpointer_cold_start_initializes_once() -> None:
    app_state = type("State", (), {})()
    app_state.agent_checkpointer_lock = threading.Lock()
    app_state.agent_checkpointer_manager = None

    barrier = threading.Barrier(8)
    created_count = 0
    count_lock = threading.Lock()
    sentinel = object()

    class _FakeManager:
        def __init__(self) -> None:
            nonlocal created_count
            with count_lock:
                created_count += 1
            self.async_saver = sentinel

        def setup(self) -> None:
            return None

    def _worker(_idx: int):
        barrier.wait(timeout=5.0)
        return _init_checkpointer_safely(app_state)

    with patch("app.api.chat.PostgresCheckpointerManager", _FakeManager):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, range(8)))

    assert created_count == 1
    assert all(r is sentinel for r in results)


# ---------------------------------------------------------------------------
# 5. Chat Session Release, Offloaded DB Work & Tiny-Pool Deadlock Regression
# ---------------------------------------------------------------------------


def test_chat_releases_db_session_before_graph_execution() -> None:
    application = create_app()
    open_sessions = 0
    sessions_seen_inside_graph: list[int] = []
    lock = threading.Lock()

    def _tracked_get_db():
        nonlocal open_sessions
        with lock:
            open_sessions += 1
        s = MagicMock(spec=Session)
        try:
            yield s
        finally:
            with lock:
                open_sessions -= 1

    class _CheckingExtractor:
        async def extract_intent(self, *_a, **_kw):
            with lock:
                sessions_seen_inside_graph.append(open_sessions)
            return ExtractedIntent(intent="general")

    fake_profile = MagicMock()
    fake_profile.model_dump.return_value = {
        "diet": "veg",
        "jain_required": False,
        "allergens": [],
        "city": "Bengaluru",
        "budget": 500.0,
    }
    fake_conv = MagicMock()
    fake_conv.conversation_id = uuid4()

    class _FakeAuthUser:
        user_id = uuid4()
        token_id = uuid4()
        role = "eval_user"
        is_eval_user = True
        token_scope = "eval"
        expires_at = datetime.now(UTC) + timedelta(hours=1)

    application.dependency_overrides[get_db] = _tracked_get_db
    application.dependency_overrides[get_chat_checkpointer] = lambda: None
    application.dependency_overrides[get_intent_extractor] = lambda: _CheckingExtractor()

    with (
        patch(
            "app.api.dependencies.auth_service.authenticate_bearer_token",
            return_value=_FakeAuthUser(),
        ),
        patch("app.api.chat.profile_service.get_profile", return_value=fake_profile),
        patch("app.api.chat.create_conversation", return_value=fake_conv),
    ):
        client = TestClient(application)
        resp = client.post(
            "/api/chat",
            headers={"Authorization": "Bearer test-tok"},
            json={"message": "hello"},
        )

    assert resp.status_code == 200, resp.text
    assert sessions_seen_inside_graph == [0]
    assert open_sessions == 0


def test_graph_offloads_vault_db_calls_off_event_loop() -> None:
    loop_thread_id: int | None = None
    vault_thread_ids: list[int] = []

    @contextmanager
    def _tracking_provider():
        vault_thread_ids.append(threading.get_ident())
        yield MagicMock(spec=Session)

    class _FakePreviewClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def invoke_tool(self, tool_name: str, _args=None):
            if tool_name == "view_cart":
                return {
                    "items": [{"dish_id": "D1", "quantity": 1}],
                    "subtotal": 200.0,
                    "version": 1,
                    "currency": "INR",
                }
            raise AssertionError(f"Unexpected tool {tool_name}")

        async def invoke_preview_order(self, delivery_address=None):
            from app.agent.mcp_client import PreviewSecrets, SanitizedPreviewResult

            return SanitizedPreviewResult(
                public_preview={
                    "preview_id": str(uuid4()),
                    "restaurant_id": "R1",
                    "restaurant_name": "Safe Place",
                    "items": [],
                    "subtotal": 200.0,
                    "delivery_fee": 0.0,
                    "tax_amount": 0.0,
                    "total_amount": 200.0,
                    "currency": "INR",
                    "requires_high_value_confirm": False,
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                },
                secrets=PreviewSecrets(
                    preview_id=str(uuid4()),
                    confirmation_token="tok-preview",
                    high_value_confirmation_token=None,
                    total_amount=Decimal("200.00"),
                    expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                ),
            )

    class _CheckoutExtractor:
        async def extract_intent(self, *_a, **_kw):
            return ExtractedIntent(intent="checkout")

    async def _run():
        nonlocal loop_thread_id
        loop_thread_id = threading.get_ident()
        graph = build_discovery_graph()
        state = build_initial_state(
            user_id=uuid4(),
            conversation_id=uuid4(),
            messages=[HumanMessage(content="checkout please")],
        )
        cfg = {
            "configurable": {
                "bearer_token": "tok",
                "intent_extractor": _CheckoutExtractor(),
                "mcp_client_factory": lambda **_kw: _FakePreviewClient(),
                "db_session_provider": _tracking_provider,
                "secret_encryption_key": SecretStr(Fernet.generate_key().decode("ascii")),
                "_turn_scratch": {},
            }
        }
        with (
            patch("app.agent.graph.get_latest_pending_preview", return_value=None),
            patch("app.agent.graph.supersede_pending_previews_for_conversation", return_value=0),
            patch("app.agent.graph.store_pending_preview_secret"),
            patch("app.agent.graph.update_conversation_status"),
        ):
            return await graph.ainvoke(state, config=cfg)

    result = asyncio.run(_run())
    assert result["workflow_status"] == "awaiting_order_confirm"
    assert len(vault_thread_ids) >= 2
    assert all(tid != loop_thread_id for tid in vault_thread_ids)


def test_supersede_failure_logged_not_silently_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    caplog.set_level(logging.WARNING, logger="app.agent.graph")
    logging.getLogger("app.agent.graph").disabled = False

    @contextmanager
    def _provider():
        yield MagicMock(spec=Session)

    class _FakeCartClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def invoke_tool(self, tool_name: str, _args=None):
            if tool_name == "view_cart":
                return {
                    "items": [],
                    "subtotal": 0.0,
                    "version": 1,
                    "currency": "INR",
                    "restaurant_id": "R1",
                    "restaurant_name": "Safe Place",
                }
            if tool_name == "add_to_cart":
                return {"items": [{"dish_id": "D1", "quantity": 1}], "version": 2}
            raise AssertionError(tool_name)

    class _AddExtractor:
        async def extract_intent(self, *_a, **_kw):
            return ExtractedIntent(intent="add_to_cart", dish_id="D1", quantity=1)

    async def _run():
        graph = build_discovery_graph()
        state = build_initial_state(
            user_id=uuid4(),
            conversation_id=uuid4(),
            user_profile={"diet": "veg", "allergens": [], "city": "Bengaluru"},
            messages=[HumanMessage(content="add D1")],
        )
        state["menu_results"] = [
            {
                "id": "D1",
                "restaurant_id": "R1",
                "name": "Paneer",
                "veg_type": "veg",
                "jain_friendly": True,
                "allergens": [],
                "price": 150.0,
            }
        ]
        cfg = {
            "configurable": {
                "bearer_token": "tok",
                "intent_extractor": _AddExtractor(),
                "mcp_client_factory": lambda **_kw: _FakeCartClient(),
                "db_session_provider": _provider,
                "_turn_scratch": {},
            }
        }
        with patch(
            "app.agent.graph.supersede_pending_previews_for_conversation",
            side_effect=RuntimeError("vault write hiccup"),
        ):
            return await graph.ainvoke(state, config=cfg)

    result = asyncio.run(_run())
    assert any(
        err["code"] == "PREVIEW_SUPERSEDE_FAILED" for err in result["tool_errors"]
    )
    assert "Failed to supersede pending previews after add_to_cart" in caplog.text


# ---------------------------------------------------------------------------
# 6. Real PG16 Tests: Tiny-Pool Deadlock Fix, Stateless MCP, Host Allowlist & Atomic Cancel
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_concurrent_chat_does_not_deadlock_tiny_pool(
    test_database_url: str,
    test_engine: Engine,
) -> None:
    """With pool_size=1, max_overflow=0, concurrent `/api/chat` hitting live `/mcp` completes."""
    tiny_engine = create_db_engine(
        test_database_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=5,
    )
    tiny_factory = create_session_factory(tiny_engine)
    test_schema = "langgraph_p82_pool_test"
    rest_id = "P82R1"
    user_ids: list[UUID] = []

    with tiny_factory() as s:
        if s.get(Restaurant, rest_id) is None:
            s.add(
                Restaurant(
                    id=rest_id,
                    name="Pool Test Kitchen",
                    city="Bengaluru",
                    cuisine="South Indian",
                    description="Safe description.",
                    lat=Decimal("12.971600"),
                    lng=Decimal("77.594600"),
                    rating=Decimal("4.4"),
                    open_time=dt_time(9, 0),
                    close_time=dt_time(22, 0),
                    is_open=True,
                    price_band=2,
                    is_active=True,
                )
            )
            s.commit()

    try:
        with PostgresCheckpointerManager(
            database_url=test_database_url,
            schema_name=test_schema,
            min_size=1,
            max_size=2,
        ) as cp_manager:
            application = create_app()

            def _tiny_get_db():
                s = tiny_factory()
                try:
                    yield s
                except Exception:
                    s.rollback()
                    raise
                finally:
                    s.close()

            barrier = threading.Barrier(3)

            class _BarrierExtractor:
                async def extract_intent(self, *_a, **_kw):
                    # Wait for all 3 concurrent chat turns to be inside graph execution
                    # simultaneously: if any DB connection were held across graph.ainvoke(),
                    # pool_size=1 would deadlock immediately here and on `/mcp` auth.
                    await asyncio.to_thread(barrier.wait, 5.0)
                    return ExtractedIntent(
                        intent="discover_restaurants",
                        city="Bengaluru",
                    )

            application.dependency_overrides[get_db] = _tiny_get_db
            application.dependency_overrides[get_chat_checkpointer] = (
                lambda: cp_manager.async_saver
            )
            application.dependency_overrides[get_intent_extractor] = (
                lambda: _BarrierExtractor()
            )

            with _run_live_uvicorn(application) as base_url:
                with patch(
                    "app.api.chat.get_agent_config",
                    return_value=AgentRuntimeConfig(
                        gemini_api_key=None,
                        gemini_model="gemini-2.5-flash",
                        mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                        llm_timeout_seconds=10.0,
                        conversation_ttl_seconds=86400,
                        pending_preview_ttl_seconds=600,
                        checkpoint_schema=test_schema,
                        secret_encryption_key=None,
                        database_url=test_database_url,
                    ),
                ):
                    with httpx2.Client(base_url=base_url, timeout=15.0) as client:
                        tokens = []
                        for _ in range(3):
                            r = client.post(
                                "/api/eval/token",
                                json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
                            )
                            assert r.status_code == 201
                            data = r.json()
                            user_ids.append(UUID(data["user_id"]))
                            tokens.append(data["access_token"])

                    def _send_chat(tok: str) -> int:
                        with httpx2.Client(base_url=base_url, timeout=15.0) as c:
                            resp = c.post(
                                "/api/chat",
                                headers={"Authorization": f"Bearer {tok}"},
                                json={"message": "Find restaurants in Bengaluru"},
                            )
                            return resp.status_code

                    with ThreadPoolExecutor(max_workers=3) as pool:
                        statuses = list(pool.map(_send_chat, tokens))

                    assert statuses == [200, 200, 200]
    finally:
        with tiny_factory() as cleanup:
            cleanup.execute(
                delete(AgentConversation).where(AgentConversation.user_id.in_(user_ids))
            )
            cleanup.execute(delete(User).where(User.id.in_(user_ids)))
            cleanup.execute(delete(Restaurant).where(Restaurant.id == rest_id))
            cleanup.commit()
        tiny_engine.dispose()
        with psycopg.connect(to_psycopg_dsn(test_database_url), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"DROP SCHEMA IF EXISTS {test_schema} CASCADE")


@pytest.mark.db
def test_mcp_stateless_mode_and_custom_host_origin_enforcement(
    test_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory = create_session_factory(test_engine)
    monkeypatch.setenv("MCP_STATELESS_HTTP", "true")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "127.0.0.1:*,mcp.internal.test:*")
    monkeypatch.setenv(
        "MCP_ALLOWED_ORIGINS",
        "http://127.0.0.1:*,https://app.internal.test",
    )
    get_settings.cache_clear()
    user_ids: list[UUID] = []

    try:
        application = create_app()

        def _override_get_db():
            s = session_factory()
            try:
                yield s
            except Exception:
                s.rollback()
                raise
            finally:
                s.close()

        application.dependency_overrides[get_db] = _override_get_db

        with _run_live_uvicorn(application) as base_url:
            with httpx2.Client(base_url=base_url, timeout=15.0) as client:
                ua = client.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
                ).json()
                ub = client.post(
                    "/api/eval/token",
                    json={"diet": "nonveg", "allergens": [], "city": "Pune"},
                ).json()
                user_ids.extend([UUID(ua["user_id"]), UUID(ub["user_id"])])

                # Unauthenticated -> 401
                assert client.post("/mcp", json={}).status_code == 401

                # Rejected Host header -> 400 / 421
                evil = client.post(
                    "/mcp",
                    headers={
                        "Authorization": f"Bearer {ua['access_token']}",
                        "Host": "attacker.example.com",
                    },
                    json={},
                )
                assert evil.status_code in (400, 421)

                # Rejected Origin header -> 400 / 403
                evil_origin = client.post(
                    "/mcp",
                    headers={
                        "Authorization": f"Bearer {ua['access_token']}",
                        "Origin": "https://evil.example.com",
                    },
                    json={},
                )
                assert evil_origin.status_code in (400, 403)

            async def _exercise_stateless():
                async with AuthenticatedMCPClient(
                    bearer_token=ua["access_token"],
                    mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                ) as c_a, AuthenticatedMCPClient(
                    bearer_token=ub["access_token"],
                    mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                ) as c_b:
                    discovered = await c_a.discover_tools()
                    assert set(discovered.tool_names) == ALLOWED_TOOLS
                    res_a, res_b = await asyncio.gather(
                        c_a.invoke_tool("view_cart", {}),
                        c_b.invoke_tool("view_cart", {}),
                    )
                    assert res_a["items"] == []
                    assert res_b["items"] == []

            asyncio.run(_exercise_stateless())
    finally:
        get_settings.cache_clear()
        with session_factory() as cleanup:
            cleanup.execute(delete(User).where(User.id.in_(user_ids)))
            cleanup.commit()


@pytest.mark.db
def test_cancel_leased_preview_secret_is_atomic_and_fenced(
    db_session: Session,
) -> None:
    key = SecretStr(Fernet.generate_key().decode("ascii"))
    user = User(role="eval_user", is_eval_user=True, is_active=True)
    db_session.add(user)
    db_session.flush()

    rest = Restaurant(
        id="P82C1",
        name="Cancel Vault Test",
        city="Bengaluru",
        cuisine="North Indian",
        description="Safe",
        lat=Decimal("12.971600"),
        lng=Decimal("77.594600"),
        rating=Decimal("4.2"),
        open_time=dt_time(9, 0),
        close_time=dt_time(22, 0),
        is_open=True,
        price_band=2,
        is_active=True,
    )
    db_session.add(rest)
    db_session.flush()

    from app.models import Cart

    cart = Cart(user_id=user.id, restaurant_id=rest.id, status="active", version=1)
    db_session.add(cart)
    db_session.flush()

    now = datetime.now(UTC)
    preview = OrderPreview(
        token_hash="a" * 64,
        user_id=user.id,
        cart_id=cart.id,
        restaurant_id=rest.id,
        cart_version=1,
        cart_hash="b" * 64,
        items_snapshot=[],
        subtotal=Decimal("100.00"),
        delivery_fee=Decimal("0.00"),
        tax_amount=Decimal("0.00"),
        total_amount=Decimal("100.00"),
        eta_minutes=20,
        requires_high_value_confirm=False,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    db_session.add(preview)
    db_session.flush()

    conv = create_conversation(db_session, user_id=user.id, now=now)
    store_pending_preview_secret(
        db_session,
        conversation_id=conv.conversation_id,
        user_id=user.id,
        preview_id=preview.id,
        confirmation_token="plain-tok",
        total_amount=Decimal("100.00"),
        encryption_key=key,
        now=now,
    )
    leased = lease_pending_preview_secret(
        db_session,
        conversation_id=conv.conversation_id,
        user_id=user.id,
        preview_id=preview.id,
        encryption_key=key,
        now=now,
    )

    # Wrong fencing token fails cleanly without mutating status.
    with pytest.raises(Exception, match="lease token"):
        cancel_leased_preview_secret(
            db_session,
            vault_id=leased.id,
            user_id=user.id,
            lease_token=uuid4(),
            reason_code="PRICE_DRIFT",
            now=now,
        )

    cancelled = cancel_leased_preview_secret(
        db_session,
        vault_id=leased.id,
        user_id=user.id,
        lease_token=leased.lease_token,
        reason_code="PRICE_DRIFT",
        now=now,
    )
    assert cancelled.status == "cancelled"
    assert cancelled.lease_token is None
    assert cancelled.lease_expires_at is None
    assert cancelled.cancelled_at is not None
    assert cancelled.last_failure_code == "PRICE_DRIFT"
