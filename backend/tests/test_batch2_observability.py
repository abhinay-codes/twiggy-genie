"""Focused tests for Batch 2 Task 1: structured logging, redaction, correlation IDs & metrics."""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging_security import SecretRedactionFilter, redact_sensitive_log_text
from app.core.middleware import RequestObservabilityMiddleware
from app.core.observability import (
    MAX_ROUTE_LABELS,
    JsonLogFormatter,
    MetricsRegistry,
    SafeTextLogFormatter,
    configure_logging,
    get_request_id,
    reset_request_id,
    resolve_request_id,
    set_request_id,
    validate_request_id,
)
from app.main import create_app


def _make_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit",
    )
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


# ---------------------------------------------------------------------------
# 1. Settings validation & backward compatibility
# ---------------------------------------------------------------------------


def test_observability_settings_defaults_normalization_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    monkeypatch.delenv("METRICS_ENABLED", raising=False)

    dev = _make_settings(monkeypatch, APP_ENV="development")
    assert dev.log_level == "INFO"
    assert dev.log_format == "json"
    assert dev.metrics_endpoint_enabled is True

    test_cfg = _make_settings(monkeypatch, APP_ENV="testing")
    assert test_cfg.metrics_endpoint_enabled is True

    # Disabled by default in staging and production
    staging = _make_settings(monkeypatch, APP_ENV="staging")
    assert staging.metrics_endpoint_enabled is False
    prod = _make_settings(monkeypatch, APP_ENV="production")
    assert prod.metrics_endpoint_enabled is False

    # Explicit overrides win in both directions
    prod_on = _make_settings(monkeypatch, APP_ENV="production", METRICS_ENABLED="true")
    assert prod_on.metrics_endpoint_enabled is True
    dev_off = _make_settings(monkeypatch, APP_ENV="development", METRICS_ENABLED="false")
    assert dev_off.metrics_endpoint_enabled is False

    # Case-insensitive normalization
    norm = _make_settings(monkeypatch, LOG_LEVEL="warning", LOG_FORMAT="TEXT")
    assert norm.log_level == "WARNING"
    assert norm.log_format == "text"

    # Invalid values rejected
    with pytest.raises(ValidationError):
        _make_settings(monkeypatch, LOG_LEVEL="VERBOSE")
    with pytest.raises(ValidationError):
        _make_settings(monkeypatch, LOG_FORMAT="xml")


# ---------------------------------------------------------------------------
# 2. Structured JSON / text logging & secret/PII/traceback redaction
# ---------------------------------------------------------------------------


def test_secret_email_cookie_api_key_and_dsn_redaction() -> None:
    samples = [
        ("Bearer tg_bearer_secret_12345", ["tg_bearer_secret_12345"]),
        ("cookie: session=SUPER_SECRET_COOKIE; sid=abc", ["SUPER_SECRET_COOKIE"]),
        ("Set-Cookie: auth=MY_SET_COOKIE_VAL; HttpOnly", ["MY_SET_COOKIE_VAL"]),
        ("[(b'cookie', b'session=BYTES_COOKIE_SECRET')]", ["BYTES_COOKIE_SECRET"]),
        ("x-api-key: API_KEY_SECRET_XYZ", ["API_KEY_SECRET_XYZ"]),
        ("x-goog-api-key: GEMINI_HEADER_SECRET", ["GEMINI_HEADER_SECRET"]),
        ("Contact customer alice.smith@example.com for order", ["alice.smith@example.com"]),
        ('{"secret": "APP_SECRET_99", "api_key": "KEY_99", "dsn": "DSN_99"}', ["APP_SECRET_99", "KEY_99", "DSN_99"]),
        ("database_url=postgresql+psycopg://u:DB_PASS_1@host/db", ["DB_PASS_1"]),
        ("redis_url=rediss://default:REDIS_PASS_2@redis:6379/0", ["REDIS_PASS_2"]),
        ("confirmation_token=tok_confirm_secret hv_" + "a" * 64, ["tok_confirm_secret", "a" * 64]),
    ]
    for raw, forbidden in samples:
        out = redact_sensitive_log_text(raw)
        for secret in forbidden:
            assert secret not in out, f"Secret {secret!r} leaked in: {out!r}"

    # Safe diagnostic message preserved verbatim
    safe = 'HTTP Request: POST http://127.0.0.1:8000/mcp "HTTP/1.1 200 OK"'
    assert redact_sensitive_log_text(safe) == safe


def test_json_formatter_allowlists_extra_and_redacts_message_and_traceback() -> None:
    formatter = JsonLogFormatter()
    tok = set_request_id("req-json-001")
    try:
        try:
            raise RuntimeError(
                "Failed for bob@example.com with Bearer SECRET_EXC_TOK and cookie: sid=EXC_COOKIE"
            )
        except RuntimeError:
            record = logging.LogRecord(
                name="app.test",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="http_request email=alice@example.com api_key=MY_KEY",
                args=(),
                exc_info=True if False else __import__("sys").exc_info(),
            )
            # Attach allowlisted and forbidden extra attributes
            record.event = "http_request"
            record.http_method = "POST"
            record.route = "/api/orders/{order_id}"
            record.status_code = 500
            record.duration_ms = 12.34
            record.sql_params = {"password": "NEVER_LOG_SQL_PARAM"}
            record.request_body = '{"secret": "NEVER_LOG_BODY"}'

        rendered = formatter.format(record)
        # Single-line valid JSON
        assert "\n" not in rendered
        data = json.loads(rendered)
        assert data["level"] == "ERROR"
        assert data["logger"] == "app.test"
        assert data["request_id"] == "req-json-001"
        assert data["timestamp"].endswith("Z")
        assert data["event"] == "http_request"
        assert data["http_method"] == "POST"
        assert data["route"] == "/api/orders/{order_id}"
        assert data["status_code"] == 500
        assert data["duration_ms"] == 12.34

        # Forbidden extra fields excluded
        assert "sql_params" not in data
        assert "request_body" not in data
        assert "NEVER_LOG_SQL_PARAM" not in rendered
        assert "NEVER_LOG_BODY" not in rendered

        # Message & exc_info sanitized
        for forbidden in ("alice@example.com", "bob@example.com", "MY_KEY", "SECRET_EXC_TOK", "EXC_COOKIE"):
            assert forbidden not in rendered
        assert "[REDACTED_EMAIL]" in data["exc_info"]
    finally:
        reset_request_id(tok)


def test_safe_text_formatter_and_redaction_filter_sanitize_exc_text() -> None:
    text_fmt = SafeTextLogFormatter()
    flt = SecretRedactionFilter()
    tok = set_request_id("req-text-002")
    try:
        rec = logging.LogRecord(
            name="app.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="boom for user@example.com",
            args=(),
            exc_info=None,
        )
        rec.exc_text = "Traceback:\nValueError: token=SECRET_EXCTEXT_123 cookie: a=COOKIE_123"
        assert flt.filter(rec) is True
        assert "SECRET_EXCTEXT_123" not in rec.exc_text
        assert "COOKIE_123" not in rec.exc_text

        out = text_fmt.format(rec)
        assert "[req=req-text-002]" in out
        assert "user@example.com" not in out
        assert "SECRET_EXCTEXT_123" not in out
    finally:
        reset_request_id(tok)


def test_configure_logging_is_idempotent_and_preserves_caplog(caplog) -> None:
    configure_logging(level="INFO", log_format="json")
    configure_logging(level="DEBUG", log_format="text")
    managed = [h for h in logging.getLogger().handlers if getattr(h, "_twiggy_managed", False)]
    assert len(managed) == 1
    assert isinstance(managed[0].formatter, SafeTextLogFormatter)

    with caplog.at_level(logging.INFO):
        logging.getLogger("app.test").info("hello_observability")
    assert "hello_observability" in caplog.text
    # Restore default JSON INFO configuration cleanly
    configure_logging(level="INFO", log_format="json")


# ---------------------------------------------------------------------------
# 3. Request correlation ID validation, headers, CORS & thread propagation
# ---------------------------------------------------------------------------


def test_request_id_validation_and_generation() -> None:
    assert validate_request_id("abc-123_XYZ.9") == "abc-123_XYZ.9"
    assert validate_request_id("  valid-id  ") == "valid-id"
    assert validate_request_id("x" * 128) == "x" * 128

    for bad in ("", "   ", "x" * 129, "bad id", "bad\r\ninject", "<script>", "héllo", None):
        assert validate_request_id(bad) is None
        generated = resolve_request_id(bad)
        assert len(generated) == 32
        assert validate_request_id(generated) == generated


def test_request_id_response_header_isolation_and_worker_thread_propagation() -> None:
    sub_app = FastAPI()
    registry = MetricsRegistry()
    sub_app.add_middleware(RequestObservabilityMiddleware, metrics_registry=registry)

    @sub_app.get("/api/ping/{item_id}")
    async def _ping(item_id: str):
        thread_req_id = await anyio.to_thread.run_sync(get_request_id)
        return {"thread_req_id": thread_req_id, "async_req_id": get_request_id()}

    @sub_app.get("/api/fail")
    async def _fail():
        raise RuntimeError("boom")

    client = TestClient(sub_app, raise_server_exceptions=False)

    # 1. Valid inbound ID echoed and propagated into anyio worker thread
    r1 = client.get("/api/ping/123", headers={"X-Request-ID": "trace.client-42"})
    assert r1.status_code == 200
    assert r1.headers["x-request-id"] == "trace.client-42"
    assert r1.json() == {
        "thread_req_id": "trace.client-42",
        "async_req_id": "trace.client-42",
    }

    # 2. Invalid inbound ID replaced with fresh generated ID
    r2 = client.get("/api/ping/456", headers={"X-Request-ID": "bad\r\nheader!"})
    assert r2.status_code == 200
    gen_id = r2.headers["x-request-id"]
    assert gen_id != "bad\r\nheader!"
    assert validate_request_id(gen_id) == gen_id
    assert r2.json()["thread_req_id"] == gen_id

    # 3. Missing inbound ID generates distinct fresh IDs per request
    r3 = client.get("/api/ping/789")
    assert r3.headers["x-request-id"] != gen_id

    # 4. Duplicate X-Request-ID headers rejected in favor of fresh generated ID
    r_dup = client.get(
        "/api/ping/000",
        headers=[("X-Request-ID", "first-id"), ("X-Request-ID", "second-id")],
    )
    assert r_dup.headers["x-request-id"] not in ("first-id", "second-id")

    # 5. Error responses (404 & 500) still carry X-Request-ID and reset context cleanly
    r_404 = client.get(f"/api/nope/{uuid4()}", headers={"X-Request-ID": "err-404"})
    assert r_404.status_code == 404
    assert r_404.headers["x-request-id"] == "err-404"

    r_500 = client.get("/api/fail", headers={"X-Request-ID": "err-500"})
    assert r_500.status_code == 500
    assert r_500.headers["x-request-id"] == "err-500"
    assert get_request_id() is None

    # 6. Concurrent requests maintain isolated request IDs across worker threads
    async def _concurrent_check() -> None:
        async def _call(idx: int) -> None:
            expected = f"concurrent-req-{idx}"
            resp = await anyio.to_thread.run_sync(
                lambda: client.get(f"/api/ping/{idx}", headers={"X-Request-ID": expected})
            )
            assert resp.headers["x-request-id"] == expected
            assert resp.json()["thread_req_id"] == expected
            assert resp.json()["async_req_id"] == expected

        async with anyio.create_task_group() as tg:
            for i in range(12):
                tg.start_soon(_call, i)

    asyncio.run(_concurrent_check())


def test_app_cors_exposes_request_id_and_error_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        application = create_app()
        client = TestClient(application)
        pre = client.options(
            "/health",
            headers={
                "Origin": "https://app.example.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Request-ID",
            },
        )
        assert pre.status_code == 200
        assert "x-request-id" in pre.headers.get("access-control-expose-headers", "").lower() or (
            "x-request-id" in pre.headers.get("access-control-allow-headers", "").lower()
        )
        resp = client.get("/health", headers={"Origin": "https://app.example.com"})
        assert "x-request-id" in resp.headers.get("access-control-expose-headers", "").lower()
        assert validate_request_id(resp.headers.get("x-request-id")) is not None
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 4. Metrics registry, cardinality bounds & `/metrics` endpoint
# ---------------------------------------------------------------------------


def test_metrics_registry_cardinality_bounds_and_prometheus_output() -> None:
    reg = MetricsRegistry(max_route_labels=3)
    reg.record_http_request(method="GET", route="/health", status_code=200, duration_seconds=0.012)
    reg.record_http_request(
        method="POST",
        route=f"/api/orders/{uuid4()}",
        status_code=201,
        duration_seconds=0.08,
    )
    reg.record_http_request(
        method="weird",
        route=f"/api/orders/{uuid4()}",
        status_code=999,
        duration_seconds=0.02,
    )
    # Overflow routes collapse to `_other` (never unbounded)
    reg.record_http_request(method="GET", route="/r1", status_code=404, duration_seconds=0.01)
    assert (
        reg.record_http_request(method="GET", route="/r2", status_code=404, duration_seconds=0.01)
        == "_other"
    )
    assert (
        reg.record_http_request(method="GET", route="/r3", status_code=404, duration_seconds=0.01)
        == "_other"
    )

    text = reg.render_prometheus()
    assert "# TYPE twiggy_http_requests_total counter" in text
    assert "# TYPE twiggy_http_requests_in_flight gauge" in text
    assert "# TYPE twiggy_http_request_duration_seconds histogram" in text
    assert 'method="GET",route="/health",status_class="2xx"' in text
    assert 'route="/api/orders/{id}"' in text
    assert 'method="OTHER",route="/api/orders/{id}",status_class="other"' in text
    assert 'route="_other"' in text
    assert "twiggy_http_requests_in_flight 0" in text

    # Forbidden PII / high-cardinality label names never appear
    for forbidden in ("user_id=", "email=", "order_id=", "conversation_id="):
        assert forbidden not in text

    # Default MAX_ROUTE_LABELS sanity check
    assert MAX_ROUTE_LABELS == 128


def test_metrics_endpoint_enabled_in_dev_and_disabled_in_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import get_settings

    # Development/testing default: enabled
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.delenv("METRICS_ENABLED", raising=False)
    get_settings.cache_clear()
    try:
        application = create_app()
        client = TestClient(application)
        r_health = client.get("/health", headers={"X-Request-ID": "m-check-1"})
        assert r_health.status_code == 200
        assert r_health.headers["x-request-id"] == "m-check-1"
        client.get(f"/api/does-not-exist/{uuid4()}")

        r_metrics = client.get("/metrics")
        assert r_metrics.status_code == 200
        assert "text/plain" in r_metrics.headers["content-type"]
        assert r_metrics.headers.get("cache-control") == "no-store"
        body = r_metrics.text
        assert 'route="/health"' in body
        assert 'route="_unmatched"' in body
        assert "m-check-1" not in body  # request IDs never leak into metrics!
    finally:
        get_settings.cache_clear()

    # Production default: disabled (404, no sensitive disclosure)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("METRICS_ENABLED", raising=False)
    get_settings.cache_clear()
    try:
        prod_app = create_app()
        r_prod = TestClient(prod_app).get("/metrics")
        assert r_prod.status_code == 404
        assert "twiggy_http_requests_total" not in r_prod.text
    finally:
        get_settings.cache_clear()

    # Production with explicit opt-in: enabled
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("METRICS_ENABLED", "true")
    get_settings.cache_clear()
    try:
        prod_on_app = create_app()
        r_prod_on = TestClient(prod_on_app).get("/metrics")
        assert r_prod_on.status_code == 200
        assert "twiggy_http_requests_total" in r_prod_on.text
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 5. F7.6 diagnostic coverage: dish_info node, readiness failures & trace safety
# ---------------------------------------------------------------------------


def test_agent_node_metrics_preserve_dish_info_and_bound_unknown() -> None:
    reg = MetricsRegistry()
    reg.record_agent_node(node_name="dish_info", duration_seconds=0.042, ok=True)
    reg.record_agent_node(node_name="dish_info", duration_seconds=0.015, ok=False)
    reg.record_agent_node(node_name="unlisted_dynamic_node", duration_seconds=0.01, ok=True)

    text = reg.render_prometheus()
    assert 'twiggy_agent_node_duration_seconds_count{node="dish_info"} 2' in text
    assert 'twiggy_agent_node_errors_total{node="dish_info"} 1' in text
    assert 'twiggy_agent_node_duration_seconds_count{node="other"} 1' in text
    assert "unlisted_dynamic_node" not in text


def test_readiness_failure_metrics_bounded_and_wired_to_ready_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import get_settings
    from app.core.database import get_db

    reg = MetricsRegistry()
    reg.record_readiness_failure(dependency="database")
    reg.record_readiness_failure(dependency="redis")
    reg.record_readiness_failure(dependency="secret_dependency_name")

    text = reg.render_prometheus()
    assert "# TYPE twiggy_readiness_failures_total counter" in text
    assert 'twiggy_readiness_failures_total{dependency="database"} 1' in text
    assert 'twiggy_readiness_failures_total{dependency="redis"} 1' in text
    assert 'twiggy_readiness_failures_total{dependency="other"} 1' in text
    assert "secret_dependency_name" not in text

    reg.reset()
    assert "twiggy_readiness_failures_total" not in reg.render_prometheus()

    # Verify /ready increments database failure counter when DB probe returns False
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.delenv("METRICS_ENABLED", raising=False)
    get_settings.cache_clear()
    try:
        application = create_app()
        application.dependency_overrides[get_db] = lambda: object()
        monkeypatch.setattr("app.main.check_database_connection", lambda _db: False)
        client = TestClient(application)
        r_ready = client.get("/ready", headers={"X-Request-ID": "ready-fail-1"})
        assert r_ready.status_code == 503
        assert r_ready.json() == {"status": "not_ready", "database": "unavailable"}
        assert r_ready.headers["x-request-id"] == "ready-fail-1"

        r_metrics = client.get("/metrics")
        assert r_metrics.status_code == 200
        assert 'twiggy_readiness_failures_total{dependency="database"} 1' in r_metrics.text
    finally:
        get_settings.cache_clear()


def test_mcp_emit_trace_ignores_callback_error_and_records_metric() -> None:
    from app.agent.mcp_client import AuthenticatedMCPClient, MCPToolTraceEvent
    from app.core.observability import get_metrics_registry, set_metrics_registry

    previous_registry = get_metrics_registry()
    reg = MetricsRegistry()
    set_metrics_registry(reg)
    try:
        def _boom(_event: MCPToolTraceEvent) -> None:
            raise RuntimeError("trace sink down")

        client = AuthenticatedMCPClient(
            mcp_server_url="http://127.0.0.1:8000/mcp",
            bearer_token="tg_dummy_nonsecret_token_for_unit_test",
            trace_callback=_boom,
        )
        event = MCPToolTraceEvent(
            tool_name="search_restaurants",
            is_write=False,
            duration_ms=25.0,
            ok=True,
            error_code=None,
            attempt=1,
            retried=False,
        )
        # Must not raise even though trace_callback raises
        client._emit_trace(event)

        text = reg.render_prometheus()
        assert 'twiggy_mcp_tool_calls_total{side="client",tool="search_restaurants",outcome="ok"} 1' in text
    finally:
        set_metrics_registry(previous_registry)
