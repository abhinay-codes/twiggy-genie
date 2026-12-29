"""Phase 6.3 tests for `AuthenticatedMCPClient` against real `/mcp` and PostgreSQL 16."""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, time as dt_time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx2
import pytest
import uvicorn
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.agent import (
    ALLOWED_TOOLS,
    AuthenticatedMCPClient,
    MCPAuthenticationError,
    MCPConnectionError,
    MCPDiscoveryError,
    MCPToolError,
    build_initial_state,
    parse_mcp_tool_error,
    validate_agent_state,
)
from app.core.database import create_session_factory, get_db
from app.core.security import hash_token
from app.main import create_app
from app.mcp import MCP_ENDPOINT_PATH
from app.models import (
    Allergen,
    AuthToken,
    Cart,
    CartItem,
    Dish,
    Order,
    OrderItem,
    OrderPreview,
    Restaurant,
    User,
)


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


def _create_app_with_engine(test_engine: Engine):
    application = create_app()
    session_factory = create_session_factory(test_engine)

    def _override_get_db() -> Generator[Session, None, None]:
        session = session_factory()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    return application


@contextmanager
def _seed_client_fixture(test_engine: Engine):
    session_factory = create_session_factory(test_engine)
    inserted_allergens: list[str] = []
    with session_factory() as s:
        existing = set(s.scalars(select(Allergen.code)).all())
        for code, name in [("peanut", "Peanut"), ("dairy", "Dairy")]:
            if code not in existing:
                s.add(Allergen(code=code, display_name=name))
                inserted_allergens.append(code)
        s.flush()
        s.add(
            Restaurant(
                id="MC01",
                name="Client Test Kitchen",
                city="Bengaluru",
                cuisine="South Indian",
                description="Clean kitchen.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.6"),
                open_time=dt_time(8, 0),
                close_time=dt_time(22, 0),
                is_open=True,
                is_active=True,
                price_band=2,
            )
        )
        s.flush()
        s.add_all(
            [
                Dish(
                    id="CD01",
                    restaurant_id="MC01",
                    name="Plain Dosa",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=1,
                    price=Decimal("200.00"),
                    prep_minutes=12,
                    rating=Decimal("4.5"),
                    is_available=True,
                ),
                Dish(
                    id="CD02",
                    restaurant_id="MC01",
                    name="Grand Thali",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=2,
                    price=Decimal("2100.00"),
                    prep_minutes=25,
                    rating=Decimal("4.8"),
                    is_available=True,
                ),
            ]
        )
        s.commit()

    try:
        yield
    finally:
        with session_factory() as cleanup:
            cleanup.execute(delete(Dish).where(Dish.id.in_(["CD01", "CD02"])))
            cleanup.execute(delete(Restaurant).where(Restaurant.id == "MC01"))
            if inserted_allergens:
                cleanup.execute(
                    delete(Allergen).where(Allergen.code.in_(inserted_allergens))
                )
            cleanup.commit()


def _cleanup_users(session_factory, user_ids: list[UUID]) -> None:
    if not user_ids:
        return
    with session_factory() as cleanup:
        order_ids = list(
            cleanup.scalars(select(Order.id).where(Order.user_id.in_(user_ids))).all()
        )
        if order_ids:
            cleanup.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
            cleanup.execute(delete(Order).where(Order.id.in_(order_ids)))
        cleanup.execute(delete(OrderPreview).where(OrderPreview.user_id.in_(user_ids)))
        cart_ids = list(
            cleanup.scalars(select(Cart.id).where(Cart.user_id.in_(user_ids))).all()
        )
        if cart_ids:
            cleanup.execute(delete(CartItem).where(CartItem.cart_id.in_(cart_ids)))
            cleanup.execute(delete(Cart).where(Cart.id.in_(cart_ids)))
        cleanup.execute(delete(User).where(User.id.in_(user_ids)))
        cleanup.commit()


# ---------------------------------------------------------------------------
# Pure unit tests: error normalization, auth validation, discovery, retry policy
# ---------------------------------------------------------------------------


def test_secret_log_redaction_filter_handles_debug_payloads_and_keeps_diagnostics() -> None:
    from app.core.logging_security import (
        SecretRedactionFilter,
        install_secret_log_protection,
        redact_sensitive_log_text,
    )

    install_secret_log_protection()
    flt = SecretRedactionFilter()

    samples = [
        ('SSE message: {"confirmation_token": "tok_abc123", "high_value_confirmation_token": "hv_111111111111111111111111111111111111"}', ["tok_abc123", "hv_111111111111111111111111111111111111"]),
        ('Sending client message: {"params": {"confirmation_token": "tok_xyz789"}}', ["tok_xyz789"]),
        ("chunk: b'event: message\\r\\ndata: {\"confirmation_token\":\"tok_chunk\"}'", ["tok_chunk"]),
        ("headers=[(b'authorization', b'Bearer tg_secret_bearer_token_42')]", ["tg_secret_bearer_token_42"]),
        ('Error {"code": "HIGH_VALUE_CONFIRMATION_REQUIRED", "hv": "hv_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}', ["hv_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]),
    ]
    for raw, forbidden in samples:
        rec = logging.LogRecord(
            name="mcp.client.streamable_http",
            level=logging.DEBUG,
            pathname=__file__,
            lineno=1,
            msg="%s",
            args=(raw,),
            exc_info=None,
        )
        assert flt.filter(rec) is True
        rendered = rec.getMessage()
        for secret in forbidden:
            assert secret not in rendered

    # Safe diagnostic messages remain untouched
    safe = "HTTP Request: POST http://127.0.0.1:8000/mcp \"HTTP/1.1 200 OK\""
    assert redact_sensitive_log_text(safe) == safe
    assert redact_sensitive_log_text("StreamableHTTP session manager started") == "StreamableHTTP session manager started"

    # Idempotent installation does not duplicate filters on loggers
    install_secret_log_protection()
    mcp_logger = logging.getLogger("mcp.client.streamable_http")
    filter_count = sum(isinstance(f, SecretRedactionFilter) for f in mcp_logger.filters)
    assert filter_count == 1
    assert mcp_logger.level >= logging.INFO


def test_error_normalization_and_token_validation() -> None:
    # Missing / malformed bearer tokens fail before network calls
    for bad in ("", "   ", "Bearer token"):
        with pytest.raises(MCPAuthenticationError):
            AuthenticatedMCPClient(bearer_token=bad)

    client = AuthenticatedMCPClient(bearer_token="secret_tok_must_not_show")
    assert "secret_tok_must_not_show" not in repr(client)

    # Structured error envelope with SDK prefix
    err = parse_mcp_tool_error(
        "get_menu",
        'Error executing tool get_menu: {"code": "UNKNOWN_ALLERGEN", "message": "Unknown allergen", "details": {"unknown_allergens": ["x"]}}',
    )
    assert err.code == "UNKNOWN_ALLERGEN"
    assert err.tool_name == "get_menu"
    assert err.details == {"unknown_allergens": ["x"]}

    # Database outage preserved cleanly
    db_err = parse_mcp_tool_error(
        "view_cart",
        'Error executing tool view_cart: {"code": "DATABASE_UNAVAILABLE", "message": "Database temporarily unavailable.", "details": {}}',
    )
    assert db_err.code == "DATABASE_UNAVAILABLE"

    # Malformed error envelope & generic server crash hide internal details
    malformed = parse_mcp_tool_error(
        "place_order",
        "Error executing tool place_order: {not-valid-json Traceback SELECT password FROM users",
    )
    assert malformed.code == "INTERNAL_TOOL_ERROR"
    assert "SELECT password" not in malformed.message
    assert "Traceback" not in malformed.message

    crash = parse_mcp_tool_error("cancel_order", "Error executing tool cancel_order")
    assert crash.code == "INTERNAL_TOOL_ERROR"

    # Schema validation error normalized to INVALID_ARGUMENT
    val_err = parse_mcp_tool_error(
        "search_restaurants",
        "Error executing tool search_restaurants: 1 validation error for search_restaurantsArguments",
    )
    assert val_err.code == "INVALID_ARGUMENT"


def test_discovery_validation_rejects_missing_and_invalid_schemas() -> None:
    async def _run() -> None:
        client = AuthenticatedMCPClient(bearer_token="tok_valid")
        fake_session = AsyncMock()
        client._session = fake_session  # type: ignore[assignment]

        # Missing expected tool -> MCPDiscoveryError
        fake_session.list_tools.return_value = SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name="search_restaurants",
                    description="desc",
                    input_schema={"type": "object"},
                    output_schema=None,
                    annotations=None,
                )
            ]
        )
        with pytest.raises(MCPDiscoveryError) as exc_info:
            await client.discover_tools()
        assert "get_menu" in exc_info.value.details["missing"]

        # Invalid input_schema -> MCPDiscoveryError
        fake_session.list_tools.return_value = SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name=name,
                    description="desc",
                    input_schema={"type": "string"} if name == "view_cart" else {"type": "object"},
                    output_schema=None,
                    annotations=None,
                )
                for name in sorted(ALLOWED_TOOLS)
            ]
        )
        with pytest.raises(MCPDiscoveryError, match="invalid input schema"):
            await client.discover_tools(force_refresh=True)

        # Valid 8 tools cached across repeated calls
        fake_session.list_tools.reset_mock()
        fake_session.list_tools.return_value = SimpleNamespace(
            tools=[
                SimpleNamespace(
                    name=name,
                    description="desc",
                    input_schema={"type": "object"},
                    output_schema={"type": "object"},
                    annotations=None,
                )
                for name in sorted(ALLOWED_TOOLS)
            ]
        )
        res1 = await client.discover_tools(force_refresh=True)
        res2 = await client.discover_tools()
        assert set(res1.tool_names) == ALLOWED_TOOLS
        assert res1 is res2
        assert fake_session.list_tools.await_count == 1

    asyncio.run(_run())


def test_retry_policy_read_retries_once_write_never_retries() -> None:
    async def _run() -> None:
        client = AuthenticatedMCPClient(bearer_token="tok_valid")
        fake_session = AsyncMock()
        client._session = fake_session  # type: ignore[assignment]

        # Read tool: 1 transient ConnectError -> succeeds on retry (2 attempts total)
        fake_session.call_tool.side_effect = [
            httpx2.ConnectError("temp network blip"),
            SimpleNamespace(is_error=False, structured_content={"items": [], "total": 0}, content=[]),
        ]
        res = await client.invoke_tool("search_restaurants", {"city": "Bengaluru"})
        assert res["total"] == 0
        assert fake_session.call_tool.await_count == 2

        # Read tool: persistent failure stops after 2 attempts
        fake_session.call_tool.reset_mock()
        fake_session.call_tool.side_effect = httpx2.ReadTimeout("timeout")
        with pytest.raises(MCPConnectionError) as read_exc:
            await client.invoke_tool("view_cart", {})
        assert read_exc.value.ambiguous_write is False
        assert fake_session.call_tool.await_count == 2

        # Write tool: NEVER retries, marks ambiguous_write=True
        for write_tool, args in (
            ("add_to_cart", {"dish_id": "CD01", "quantity": 1}),
            ("place_order", {"preview_id": "00000000-0000-0000-0000-000000000001", "confirmation_token": "tok"}),
            ("cancel_order", {"order_id": "00000000-0000-0000-0000-000000000001"}),
        ):
            fake_session.call_tool.reset_mock()
            fake_session.call_tool.side_effect = httpx2.ReadTimeout("write timeout")
            with pytest.raises(MCPConnectionError) as write_exc:
                await client.invoke_tool(write_tool, args)
            assert write_exc.value.code == "AMBIGUOUS_WRITE_FAILURE"
            assert write_exc.value.ambiguous_write is True
            assert fake_session.call_tool.await_count == 1

    asyncio.run(_run())


def test_client_rejects_forbidden_and_unknown_arguments_locally() -> None:
    async def _run() -> None:
        client = AuthenticatedMCPClient(bearer_token="tok_valid")
        fake_session = AsyncMock()
        client._session = fake_session  # type: ignore[assignment]

        with pytest.raises(MCPToolError) as e1:
            await client.invoke_tool("nonexistent_tool", {})
        assert e1.value.code == "UNKNOWN_TOOL"

        with pytest.raises(MCPToolError) as e2:
            await client.invoke_tool("view_cart", {"user_id": "spoofed"})
        assert e2.value.code == "INVALID_ARGUMENT"

        with pytest.raises(MCPToolError) as e3:
            await client.invoke_tool("place_order", {"user_confirmed": True})
        assert e3.value.code == "INVALID_ARGUMENT"

        with pytest.raises(MCPToolError) as e4:
            await client.invoke_tool("search_restaurants", {"unexpected_param": 123})
        assert e4.value.code == "INVALID_ARGUMENT"

        assert fake_session.call_tool.await_count == 0

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Full live integration tests against `/mcp` + PostgreSQL 16.16
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_authenticated_mcp_client_all_eight_tools_errors_secrets_and_isolation(
    test_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    session_factory = create_session_factory(test_engine)
    user_ids: list[UUID] = []

    with _seed_client_fixture(test_engine):
        application = _create_app_with_engine(test_engine)
        try:
            with _run_live_uvicorn(application) as base_url:
                mcp_url = f"{base_url}{MCP_ENDPOINT_PATH}"
                with httpx2.Client(base_url=base_url) as rest:
                    ua_resp = rest.post(
                        "/api/eval/token",
                        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
                    )
                    ua = ua_resp.json()
                    if "user_id" in ua:
                        user_ids.append(UUID(ua["user_id"]))
                    ub_resp = rest.post(
                        "/api/eval/token",
                        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 5000},
                    )
                    ub = ub_resp.json()
                    if "user_id" in ub:
                        user_ids.append(UUID(ub["user_id"]))
                    uexp_resp = rest.post(
                        "/api/eval/token",
                        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
                    )
                    uexp = uexp_resp.json()
                    if "user_id" in uexp:
                        user_ids.append(UUID(uexp["user_id"]))

                # Expire uexp token directly
                with session_factory() as s:
                    row = s.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(uexp["access_token"])))
                    assert row is not None
                    row.created_at = datetime.now(UTC) - timedelta(hours=2)
                    row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
                    s.commit()

                async def _run_integration() -> None:
                    # A. Invalid & expired bearer tokens rejected as MCPAuthenticationError
                    with pytest.raises(MCPAuthenticationError):
                        async with AuthenticatedMCPClient(bearer_token="tg_bad_token", mcp_server_url=mcp_url):
                            pass
                    with pytest.raises(MCPAuthenticationError):
                        async with AuthenticatedMCPClient(bearer_token=uexp["access_token"], mcp_server_url=mcp_url):
                            pass

                    # B + C + D + E: Full lifecycle for User A
                    async with AuthenticatedMCPClient(bearer_token=ua["access_token"], mcp_server_url=mcp_url) as client_a:
                        disc = await client_a.discover_tools()
                        assert set(disc.tool_names) == ALLOWED_TOOLS

                        # 1. search_restaurants
                        rests = await client_a.invoke_tool("search_restaurants", {"city": "Bengaluru"})
                        assert [r["id"] for r in rests["items"]] == ["MC01"]

                        # 2. get_menu + error RESTAURANT_NOT_FOUND
                        menu = await client_a.invoke_tool("get_menu", {"restaurant_id": "MC01"})
                        assert sorted(d["id"] for d in menu["items"]) == ["CD01", "CD02"]
                        with pytest.raises(MCPToolError) as rest_err:
                            await client_a.invoke_tool("get_menu", {"restaurant_id": "NOPE"})
                        assert rest_err.value.code == "RESTAURANT_NOT_FOUND"

                        # 3. view_cart (empty) + preview_order EMPTY_CART
                        assert (await client_a.invoke_tool("view_cart", {}))["items"] == []
                        with pytest.raises(MCPToolError) as empty_err:
                            await client_a.invoke_tool("preview_order", {})
                        assert empty_err.value.code == "EMPTY_CART"

                        # 4. add_to_cart
                        cart = await client_a.invoke_tool("add_to_cart", {"dish_id": "CD01", "quantity": 1})
                        assert cart["subtotal"] == 200.0

                        # 5. Ordinary invoke_tool("preview_order") strips tokens
                        plain_preview = await client_a.invoke_tool("preview_order", {})
                        assert "confirmation_token" not in plain_preview
                        assert "high_value_confirmation_token" not in plain_preview

                        # 5b. Dedicated invoke_preview_order separates secrets
                        sep_preview = await client_a.invoke_preview_order()
                        assert "confirmation_token" not in sep_preview.public_preview
                        assert "high_value_confirmation_token" not in sep_preview.public_preview
                        assert sep_preview.secrets.confirmation_token not in repr(sep_preview.secrets)

                        # Sanitized preview is safe for AgentState validation
                        st = build_initial_state(
                            user_id=ua["user_id"],
                            conversation_id="11111111-1111-1111-1111-111111111111",
                        )
                        st["checkout_preview"] = sep_preview.public_preview
                        validate_agent_state(st)

                        # PRICE_DRIFT error normalized
                        with session_factory() as s:
                            d1 = s.get(Dish, "CD01")
                            assert d1 is not None
                            d1.price = Decimal("220.00")
                            s.commit()
                        with pytest.raises(MCPToolError) as drift_err:
                            await client_a.invoke_tool(
                                "place_order",
                                {
                                    "preview_id": sep_preview.secrets.preview_id,
                                    "confirmation_token": sep_preview.secrets.confirmation_token,
                                },
                            )
                        assert drift_err.value.code == "PRICE_DRIFT"
                        with session_factory() as s:
                            d1 = s.get(Dish, "CD01")
                            assert d1 is not None
                            d1.price = Decimal("200.00")
                            s.commit()

                        # PREVIEW_EXPIRED error normalized
                        with session_factory() as s:
                            pr = s.get(OrderPreview, UUID(sep_preview.secrets.preview_id))
                            assert pr is not None
                            pr.created_at = datetime.now(UTC) - timedelta(minutes=20)
                            pr.expires_at = datetime.now(UTC) - timedelta(minutes=5)
                            s.commit()
                        with pytest.raises(MCPToolError) as exp_err:
                            await client_a.invoke_tool(
                                "place_order",
                                {
                                    "preview_id": sep_preview.secrets.preview_id,
                                    "confirmation_token": sep_preview.secrets.confirmation_token,
                                },
                            )
                        assert exp_err.value.code == "PREVIEW_EXPIRED"

                        # Fresh preview -> 6. place_order
                        fresh = await client_a.invoke_preview_order()
                        order = await client_a.invoke_tool(
                            "place_order",
                            {
                                "preview_id": fresh.secrets.preview_id,
                                "confirmation_token": fresh.secrets.confirmation_token,
                            },
                        )
                        order_id = order["id"]
                        assert order["status"] == "confirmed"

                        # 7. track_order + ORDER_NOT_FOUND
                        tracked = await client_a.invoke_tool("track_order", {"order_id": order_id})
                        assert tracked["status"] == "confirmed"
                        with pytest.raises(MCPToolError) as miss_ord:
                            await client_a.invoke_tool(
                                "track_order",
                                {"order_id": "00000000-0000-0000-0000-000000000099"},
                            )
                        assert miss_ord.value.code == "ORDER_NOT_FOUND"

                        # 8. cancel_order
                        cancelled = await client_a.invoke_tool(
                            "cancel_order", {"order_id": order_id, "reason": "Test cancel"}
                        )
                        assert cancelled["status"] == "cancelled"

                    # Confirm session & token released after exit
                    assert client_a._session is None
                    assert client_a._bearer_token is None

                    # High-value preview secret stripping + HIGH_VALUE_CONFIRMATION_REQUIRED
                    # + concurrent isolation with User A
                    async def _user_b_hv_flow() -> tuple[str, str]:
                        async with AuthenticatedMCPClient(bearer_token=ub["access_token"], mcp_server_url=mcp_url) as cb:
                            await cb.invoke_tool("add_to_cart", {"dish_id": "CD02", "quantity": 1})
                            hv_prev = await cb.invoke_preview_order()
                            assert "high_value_confirmation_token" not in hv_prev.public_preview
                            assert hv_prev.secrets.high_value_confirmation_token is not None
                            assert hv_prev.secrets.high_value_confirmation_token not in repr(hv_prev.secrets)

                            with pytest.raises(MCPToolError) as hv_err:
                                await cb.invoke_tool(
                                    "place_order",
                                    {
                                        "preview_id": hv_prev.secrets.preview_id,
                                        "confirmation_token": hv_prev.secrets.confirmation_token,
                                    },
                                )
                            assert hv_err.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"

                            # User B cannot track User A's order
                            with pytest.raises(MCPToolError) as cross_b:
                                await cb.invoke_tool("track_order", {"order_id": order_id})
                            assert cross_b.value.code == "ORDER_NOT_FOUND"

                            return (
                                hv_prev.secrets.confirmation_token,
                                hv_prev.secrets.high_value_confirmation_token,
                            )

                    # Run concurrent sessions for A and B
                    async def _user_a_cart_only() -> None:
                        async with AuthenticatedMCPClient(bearer_token=ua["access_token"], mcp_server_url=mcp_url) as ca:
                            assert (await ca.invoke_tool("view_cart", {}))["items"] == []

                    _, (hv_c, hv_t) = await asyncio.gather(_user_a_cart_only(), _user_b_hv_flow())

                    # Verify NO bearer tokens, Authorization headers, or preview secrets
                    # appear in ANY log record across ALL namespaces even with DEBUG enabled!
                    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
                    for secret in (ua["access_token"], ub["access_token"], hv_c, hv_t):
                        assert secret not in all_logs
                    assert "Bearer " not in all_logs or "Bearer [REDACTED]" in all_logs

                    # Confirm ordinary safe diagnostic messages remain usable.
                    assert any(
                        "StreamableHTTP session manager started" in rec.getMessage()
                        or "HTTP Request:" in rec.getMessage()
                        for rec in caplog.records
                    )

                asyncio.run(_run_integration())
        finally:
            _cleanup_users(session_factory, user_ids)
