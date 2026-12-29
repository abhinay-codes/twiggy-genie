"""Phase 5.3 protocol-level tests for write/mutation MCP tools on real PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, time as dt_time, timedelta
from decimal import Decimal
from uuid import UUID

import httpx2
import pytest
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.core.database import create_session_factory, get_db
from app.main import create_app
from app.mcp import MCP_ENDPOINT_PATH, create_mcp_server
from app.mcp.tools import ALL_TOOL_NAMES, READ_TOOL_NAMES, WRITE_TOOL_NAMES
from app.models import (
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
    UserProfile,
)
from app.services import order_service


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
    assert server.started, "Live uvicorn test server failed to start."
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        assert not thread.is_alive(), "Live uvicorn test server did not shut down cleanly."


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


def _extract_error_payload(result) -> dict:
    assert result.is_error is True
    assert result.content
    raw = result.content[0].text
    idx = raw.find("{")
    assert idx != -1, f"Expected JSON error payload, got: {raw!r}"
    return json.loads(raw[idx:])


def _structured_or_json(result) -> dict:
    assert result.is_error is False, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


@contextmanager
def _seed_write_fixture(test_engine: Engine):
    session_factory = create_session_factory(test_engine)
    inserted_allergens: list[str] = []
    rest_ids = ["MW01", "MW02", "MW03", "MW04"]
    dish_ids = ["WD01", "WD02", "WD03", "WD04", "WD05", "WD06", "WD07", "WD08", "WD09"]
    committed = False

    try:
        with session_factory() as s:
            existing_allergens = set(s.scalars(select(Allergen.code)).all())
            for code, display_name in [
                ("dairy", "Dairy"),
                ("egg", "Egg"),
                ("gluten", "Gluten"),
                ("peanut", "Peanut"),
                ("shellfish", "Shellfish"),
                ("soy", "Soy"),
                ("tree_nut", "Tree Nut"),
            ]:
                if code not in existing_allergens:
                    s.add(Allergen(code=code, display_name=display_name))
                    inserted_allergens.append(code)
            s.flush()

            s.add_all(
                [
                    Restaurant(
                        id="MW01",
                        name="Open Garden",
                        city="Bengaluru",
                        cuisine="South Indian",
                        description="Active open restaurant.",
                        lat=Decimal("12.971600"),
                        lng=Decimal("77.594600"),
                        rating=Decimal("4.6"),
                        open_time=dt_time(8, 0),
                        close_time=dt_time(22, 0),
                        is_open=True,
                        is_active=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="MW02",
                        name="Second Kitchen",
                        city="Bengaluru",
                        cuisine="North Indian",
                        description="Different active open restaurant.",
                        lat=Decimal("12.950000"),
                        lng=Decimal("77.600000"),
                        rating=Decimal("4.4"),
                        open_time=dt_time(9, 0),
                        close_time=dt_time(22, 0),
                        is_open=True,
                        is_active=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="MW03",
                        name="Closed Kitchen",
                        city="Bengaluru",
                        cuisine="Chinese",
                        description="Closed restaurant.",
                        lat=Decimal("12.960000"),
                        lng=Decimal("77.610000"),
                        rating=Decimal("4.1"),
                        open_time=dt_time(18, 0),
                        close_time=dt_time(23, 0),
                        is_open=False,
                        is_active=True,
                        price_band=2,
                    ),
                    Restaurant(
                        id="MW04",
                        name="Inactive Kitchen",
                        city="Bengaluru",
                        cuisine="Italian",
                        description="Inactive restaurant.",
                        lat=Decimal("12.940000"),
                        lng=Decimal("77.620000"),
                        rating=Decimal("4.0"),
                        open_time=dt_time(10, 0),
                        close_time=dt_time(22, 0),
                        is_open=True,
                        is_active=False,
                        price_band=2,
                    ),
                ]
            )
            s.flush()

            s.add_all(
                [
                    Dish(
                        id="WD01",
                        restaurant_id="MW01",
                        name="Veg Idli Platter",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=1,
                        price=Decimal("200.00"),
                        prep_minutes=10,
                        rating=Decimal("4.5"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD02",
                        restaurant_id="MW01",
                        name="Peanut Chutney Dosa",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=2,
                        price=Decimal("180.00"),
                        prep_minutes=15,
                        rating=Decimal("4.4"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD03",
                        restaurant_id="MW01",
                        name="Egg Masala",
                        veg_type="egg",
                        jain_friendly=False,
                        spice_level=3,
                        price=Decimal("250.00"),
                        prep_minutes=18,
                        rating=Decimal("4.3"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD04",
                        restaurant_id="MW01",
                        name="Sold Out Curry",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=1,
                        price=Decimal("150.00"),
                        prep_minutes=12,
                        rating=Decimal("4.2"),
                        is_available=False,
                    ),
                    Dish(
                        id="WD05",
                        restaurant_id="MW01",
                        name="Royal Feast Platter",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=2,
                        price=Decimal("2000.00"),  # Exact high-value boundary
                        prep_minutes=25,
                        rating=Decimal("4.9"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD06",
                        restaurant_id="MW01",
                        name="Grand Banquet",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=2,
                        price=Decimal("2000.01"),  # Strictly above 2000.00 boundary
                        prep_minutes=30,
                        rating=Decimal("4.9"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD07",
                        restaurant_id="MW02",
                        name="Second Rest Paneer",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=2,
                        price=Decimal("260.00"),
                        prep_minutes=20,
                        rating=Decimal("4.3"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD08",
                        restaurant_id="MW03",
                        name="Closed Noodles",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=2,
                        price=Decimal("190.00"),
                        prep_minutes=15,
                        rating=Decimal("4.0"),
                        is_available=True,
                    ),
                    Dish(
                        id="WD09",
                        restaurant_id="MW04",
                        name="Inactive Pasta",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=1,
                        price=Decimal("220.00"),
                        prep_minutes=15,
                        rating=Decimal("4.0"),
                        is_available=True,
                    ),
                ]
            )
            s.flush()
            s.add(DishAllergen(dish_id="WD02", allergen_code="peanut"))
            s.add(DishAllergen(dish_id="WD03", allergen_code="egg"))
            s.commit()
            committed = True

        yield inserted_allergens
    finally:
        if committed:
            with session_factory() as cleanup:
                cleanup.execute(delete(Dish).where(Dish.id.in_(dish_ids)))
                cleanup.execute(delete(Restaurant).where(Restaurant.id.in_(rest_ids)))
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


def _issue_user(rest: httpx2.Client, **overrides) -> dict:
    payload = {
        "diet": "veg",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "budget": 500,
        "delivery_address": "123 MG Road, Bengaluru",
    }
    payload.update(overrides)
    r = rest.post("/api/eval/token", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Pure unit tests (no DB required)
# ---------------------------------------------------------------------------


def test_write_tools_fail_closed_without_mcp_context() -> None:
    server = create_mcp_server()
    calls = [
        ("add_to_cart", {"dish_id": "D0001", "quantity": 1}),
        ("preview_order", {}),
        (
            "place_order",
            {
                "preview_id": "00000000-0000-0000-0000-000000000001",
                "confirmation_token": "tok_placeholder",
            },
        ),
        ("cancel_order", {"order_id": "00000000-0000-0000-0000-000000000001"}),
    ]
    for name, args in calls:
        with pytest.raises(ToolError) as exc_info:
            asyncio.run(server.call_tool(name, args))
        assert "AUTHENTICATION_FAILED" in str(exc_info.value)


def test_discovery_annotations_and_no_user_id_or_fake_consent() -> None:
    server = create_mcp_server()
    tools = asyncio.run(server.list_tools())
    by_name = {t.name: t for t in tools}

    assert sorted(by_name.keys()) == sorted(ALL_TOOL_NAMES)
    assert len(tools) == 8
    assert set(READ_TOOL_NAMES).issubset(by_name.keys())
    assert set(WRITE_TOOL_NAMES).issubset(by_name.keys())

    # No tool accepts user_id or a fake user_confirmed boolean
    for name, tool in by_name.items():
        props = tool.input_schema.get("properties", {})
        assert "user_id" not in props, name
        assert "user_confirmed" not in props, name
        assert tool.description and len(tool.description) > 20, name
        assert tool.output_schema is not None, name

    # Verify exact ToolAnnotations
    assert by_name["add_to_cart"].annotations.read_only_hint is False
    assert by_name["add_to_cart"].annotations.destructive_hint is False
    assert by_name["add_to_cart"].annotations.idempotent_hint is False

    assert by_name["preview_order"].annotations.read_only_hint is False
    assert by_name["preview_order"].annotations.destructive_hint is False
    assert by_name["preview_order"].annotations.idempotent_hint is False

    assert by_name["place_order"].annotations.read_only_hint is False
    assert by_name["place_order"].annotations.destructive_hint is True
    assert by_name["place_order"].annotations.idempotent_hint is False

    assert by_name["cancel_order"].annotations.read_only_hint is False
    assert by_name["cancel_order"].annotations.destructive_hint is True
    assert by_name["cancel_order"].annotations.idempotent_hint is True

    # Repeated create_app() does not duplicate registrations
    app1 = create_app()
    app2 = create_app()
    assert len(asyncio.run(app1.state.mcp_runtime.server.list_tools())) == 8
    assert len(asyncio.run(app2.state.mcp_runtime.server.list_tools())) == 8


# ---------------------------------------------------------------------------
# Full official MCP client integration tests against PostgreSQL 16
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_mcp_write_tools_end_to_end_guards_and_concurrency(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    created_user_ids: list[UUID] = []

    with _seed_write_fixture(test_engine):
        application = _create_app_with_engine(test_engine)
        try:
            with _run_live_uvicorn(application) as base_url:
                with httpx2.Client(base_url=base_url) as rest:
                    user_a = _issue_user(rest, diet="veg", allergens=["peanut"], budget=350)
                    created_user_ids.append(UUID(user_a["user_id"]))
                    user_b = _issue_user(rest, diet="jain", allergens=[], budget=5000)
                    created_user_ids.append(UUID(user_b["user_id"]))
                    user_c = _issue_user(rest, diet="veg", allergens=[], budget=5000)
                    created_user_ids.append(UUID(user_c["user_id"]))
                    user_d = _issue_user(rest, diet="veg", allergens=[], budget=5000)
                    created_user_ids.append(UUID(user_d["user_id"]))

                mcp_url = f"{base_url}{MCP_ENDPOINT_PATH}"

                async def _run_all() -> None:
                    # -------------------------------------------------------
                    # B. add_to_cart + C. preview_order (User A)
                    # -------------------------------------------------------
                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_a['access_token']}"},
                    ) as http_a:
                        async with streamable_http_client(
                            mcp_url, http_client=http_a, terminate_on_close=True
                        ) as (r_a, w_a):
                            async with ClientSession(r_a, w_a) as sess_a:
                                await sess_a.initialize()

                                # Empty cart preview rejected
                                empty_prev = _extract_error_payload(
                                    await sess_a.call_tool("preview_order", {})
                                )
                                assert empty_prev["code"] == "EMPTY_CART"

                                # Invalid quantity bounds
                                assert (await sess_a.call_tool("add_to_cart", {"dish_id": "WD01", "quantity": 0})).is_error is True
                                assert (await sess_a.call_tool("add_to_cart", {"dish_id": "WD01", "quantity": 101})).is_error is True

                                # Invalid / unavailable / closed / inactive dishes
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "NOPE", "quantity": 1})
                                )["code"] == "DISH_NOT_FOUND"
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD04", "quantity": 1})
                                )["code"] == "DISH_NOT_FOUND"
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD08", "quantity": 1})
                                )["code"] == "RESTAURANT_CLOSED"
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD09", "quantity": 1})
                                )["code"] == "RESTAURANT_INACTIVE"

                                # Diet & allergen restrictions
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD03", "quantity": 1})
                                )["code"] == "DIET_VIOLATION"
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD02", "quantity": 1})
                                )["code"] == "ALLERGEN_VIOLATION"

                                # Successful add + duplicate increments + qty overflow + version conflict
                                c1 = _structured_or_json(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD01", "quantity": 1})
                                )
                                assert c1["version"] == 1
                                assert c1["subtotal"] == 200.0
                                assert c1["exceeds_budget"] is False
                                assert c1["budget_remaining"] == 150.0

                                c2 = _structured_or_json(
                                    await sess_a.call_tool(
                                        "add_to_cart",
                                        {"dish_id": "WD01", "quantity": 1, "expected_version": 1},
                                    )
                                )
                                assert c2["version"] == 2
                                assert c2["items"][0]["quantity"] == 2
                                assert c2["subtotal"] == 400.0
                                assert c2["exceeds_budget"] is True
                                assert c2["budget_remaining"] == -50.0

                                # Quantity overflow (>100)
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD01", "quantity": 99})
                                )["code"] == "QUANTITY_LIMIT_EXCEEDED"

                                # Stale expected_version
                                assert _extract_error_payload(
                                    await sess_a.call_tool(
                                        "add_to_cart",
                                        {"dish_id": "WD01", "quantity": 1, "expected_version": 1},
                                    )
                                )["code"] == "CART_VERSION_CONFLICT"

                                # Cross-restaurant cart conflict
                                assert _extract_error_payload(
                                    await sess_a.call_tool("add_to_cart", {"dish_id": "WD07", "quantity": 1})
                                )["code"] == "CROSS_RESTAURANT_CART"

                                # Blank delivery_address rejected
                                assert _extract_error_payload(
                                    await sess_a.call_tool("preview_order", {"delivery_address": "   "})
                                )["code"] == "INVALID_ARGUMENT"

                                # Successful preview with one-time address override
                                prev_a = _structured_or_json(
                                    await sess_a.call_tool(
                                        "preview_order",
                                        {"delivery_address": "99 Indiranagar, Bengaluru"},
                                    )
                                )
                                assert prev_a["total_amount"] == 400.0
                                assert prev_a["exceeds_budget"] is True
                                assert prev_a["budget_remaining"] == -50.0
                                assert prev_a["requires_high_value_confirm"] is False
                                assert prev_a["delivery_address"] == "99 Indiranagar, Bengaluru"

                                # Verify profile address was NOT mutated
                                with session_factory() as s:
                                    prof = s.get(UserProfile, UUID(user_a["user_id"]))
                                    assert prof is not None and prof.delivery_address == "123 MG Road, Bengaluru"

                                # Preview drift check: change dish price -> place_order returns PRICE_DRIFT
                                # AND preview remains unconsumed!
                                with session_factory() as s:
                                    d1 = s.get(Dish, "WD01")
                                    assert d1 is not None
                                    d1.price = Decimal("210.00")
                                    s.commit()

                                drift_err = _extract_error_payload(
                                    await sess_a.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_a["preview_id"],
                                            "confirmation_token": prev_a["confirmation_token"],
                                        },
                                    )
                                )
                                assert drift_err["code"] == "PRICE_DRIFT"
                                with session_factory() as s:
                                    pr = s.get(OrderPreview, UUID(prev_a["preview_id"]))
                                    assert pr is not None and pr.consumed_at is None

                                # Restore dish price and verify fresh preview after drift
                                with session_factory() as s:
                                    d1 = s.get(Dish, "WD01")
                                    assert d1 is not None
                                    d1.price = Decimal("200.00")
                                    s.commit()

                                # Expire prev_a manually and confirm PREVIEW_EXPIRED
                                with session_factory() as s:
                                    pr = s.get(OrderPreview, UUID(prev_a["preview_id"]))
                                    assert pr is not None
                                    pr.created_at = datetime.now(UTC) - timedelta(minutes=20)
                                    pr.expires_at = datetime.now(UTC) - timedelta(minutes=5)
                                    s.commit()

                                exp_err = _extract_error_payload(
                                    await sess_a.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_a["preview_id"],
                                            "confirmation_token": prev_a["confirmation_token"],
                                        },
                                    )
                                )
                                assert exp_err["code"] == "PREVIEW_EXPIRED"

                                # Fresh preview + dish becomes unavailable -> preview_order fails & place_order rolls back
                                prev_a2 = _structured_or_json(await sess_a.call_tool("preview_order", {}))
                                with session_factory() as s:
                                    d1 = s.get(Dish, "WD01")
                                    assert d1 is not None
                                    d1.is_available = False
                                    s.commit()
                                assert _extract_error_payload(
                                    await sess_a.call_tool("preview_order", {})
                                )["code"] == "ORDER_DISH_UNAVAILABLE"
                                assert _extract_error_payload(
                                    await sess_a.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_a2["preview_id"],
                                            "confirmation_token": prev_a2["confirmation_token"],
                                        },
                                    )
                                )["code"] == "ORDER_DISH_UNAVAILABLE"
                                with session_factory() as s:
                                    pr2 = s.get(OrderPreview, UUID(prev_a2["preview_id"]))
                                    assert pr2 is not None and pr2.consumed_at is None
                                    d1 = s.get(Dish, "WD01")
                                    assert d1 is not None
                                    d1.is_available = True
                                    s.commit()

                                # Place valid normal order + duplicate submission rejected
                                order_a = _structured_or_json(
                                    await sess_a.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_a2["preview_id"],
                                            "confirmation_token": prev_a2["confirmation_token"],
                                        },
                                    )
                                )
                                assert order_a["status"] == "confirmed"
                                assert order_a["total_amount"] == 400.0
                                assert order_a["high_value_confirmed"] is False

                                dup_err = _extract_error_payload(
                                    await sess_a.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_a2["preview_id"],
                                            "confirmation_token": prev_a2["confirmation_token"],
                                        },
                                    )
                                )
                                assert dup_err["code"] == "PREVIEW_ALREADY_USED"

                                # Cart is empty after placement
                                cart_after = _structured_or_json(await sess_a.call_tool("view_cart", {}))
                                assert cart_after["items"] == []

                                # Invalid preview ID
                                assert _extract_error_payload(
                                    await sess_a.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": "00000000-0000-0000-0000-000000000099",
                                            "confirmation_token": "wrong_token",
                                        },
                                    )
                                )["code"] == "PREVIEW_NOT_FOUND"

                                # Cancel order (unknown -> ORDER_NOT_FOUND, valid -> cancelled, repeat -> idempotent)
                                assert _extract_error_payload(
                                    await sess_a.call_tool(
                                        "cancel_order",
                                        {"order_id": "00000000-0000-0000-0000-000000000099"},
                                    )
                                )["code"] == "ORDER_NOT_FOUND"

                                c_resp1 = _structured_or_json(
                                    await sess_a.call_tool(
                                        "cancel_order",
                                        {"order_id": order_a["id"], "reason": "  Changed mind  "},
                                    )
                                )
                                assert c_resp1["status"] == "cancelled"
                                assert c_resp1["cancellation_reason"] == "Changed mind"

                                c_resp2 = _structured_or_json(
                                    await sess_a.call_tool(
                                        "cancel_order",
                                        {"order_id": order_a["id"], "reason": "Different reason"},
                                    )
                                )
                                assert c_resp2["status"] == "cancelled"
                                assert c_resp2["cancelled_at"] == c_resp1["cancelled_at"]
                                assert c_resp2["cancellation_reason"] == "Changed mind"

                    # -------------------------------------------------------
                    # User B: cross-user isolation + exact ₹2,000.00 boundary
                    # -------------------------------------------------------
                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_b['access_token']}"},
                    ) as http_b:
                        async with streamable_http_client(
                            mcp_url, http_client=http_b, terminate_on_close=True
                        ) as (r_b, w_b):
                            async with ClientSession(r_b, w_b) as sess_b:
                                await sess_b.initialize()

                                # User B cart is isolated from A
                                assert _structured_or_json(await sess_b.call_tool("view_cart", {}))["items"] == []

                                # Cross-user cancel & place_order denied
                                assert _extract_error_payload(
                                    await sess_b.call_tool("cancel_order", {"order_id": order_a["id"]})
                                )["code"] == "ORDER_NOT_FOUND"
                                assert _extract_error_payload(
                                    await sess_b.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_a2["preview_id"],
                                            "confirmation_token": prev_a2["confirmation_token"],
                                        },
                                    )
                                )["code"] == "PREVIEW_NOT_FOUND"

                                # Exactly ₹2,000.00 -> NO high-value confirmation required!
                                _structured_or_json(
                                    await sess_b.call_tool("add_to_cart", {"dish_id": "WD05", "quantity": 1})
                                )
                                prev_2000 = _structured_or_json(await sess_b.call_tool("preview_order", {}))
                                assert prev_2000["total_amount"] == 2000.0
                                assert prev_2000["requires_high_value_confirm"] is False
                                assert prev_2000["high_value_confirmation_token"] is None

                                ord_2000 = _structured_or_json(
                                    await sess_b.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_2000["preview_id"],
                                            "confirmation_token": prev_2000["confirmation_token"],
                                        },
                                    )
                                )
                                assert ord_2000["total_amount"] == 2000.0
                                assert ord_2000["high_value_confirmed"] is False

                                # Advance through preparing -> out_for_delivery -> delivered; cancel rejected at each
                                for expected_status in ("preparing", "out_for_delivery", "delivered"):
                                    with session_factory() as s:
                                        adv = order_service.internal_advance_order_status(
                                            s, UUID(ord_2000["id"])
                                        )
                                        assert adv.status == expected_status
                                    canc_err = _extract_error_payload(
                                        await sess_b.call_tool("cancel_order", {"order_id": ord_2000["id"]})
                                    )
                                    assert canc_err["code"] == "INVALID_ORDER_TRANSITION"

                    # -------------------------------------------------------
                    # User C: strictly > ₹2,000.00 high-value confirmation
                    # -------------------------------------------------------
                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_c['access_token']}"},
                    ) as http_c:
                        async with streamable_http_client(
                            mcp_url, http_client=http_c, terminate_on_close=True
                        ) as (r_c, w_c):
                            async with ClientSession(r_c, w_c) as sess_c:
                                await sess_c.initialize()

                                _structured_or_json(
                                    await sess_c.call_tool("add_to_cart", {"dish_id": "WD06", "quantity": 1})
                                )
                                prev_hv = _structured_or_json(await sess_c.call_tool("preview_order", {}))
                                assert prev_hv["total_amount"] == 2000.01
                                assert prev_hv["requires_high_value_confirm"] is True
                                assert prev_hv["high_value_confirmation_token"] is not None

                                # Missing high-value token rejected AND preview NOT consumed
                                missing_hv = _extract_error_payload(
                                    await sess_c.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_hv["preview_id"],
                                            "confirmation_token": prev_hv["confirmation_token"],
                                        },
                                    )
                                )
                                assert missing_hv["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"

                                # Invalid high-value token rejected AND preview NOT consumed
                                bad_hv = _extract_error_payload(
                                    await sess_c.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_hv["preview_id"],
                                            "confirmation_token": prev_hv["confirmation_token"],
                                            "high_value_confirmation_token": "hv_forged_token",
                                        },
                                    )
                                )
                                assert bad_hv["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"

                                with session_factory() as s:
                                    hv_row = s.get(OrderPreview, UUID(prev_hv["preview_id"]))
                                    assert hv_row is not None and hv_row.consumed_at is None

                                # Valid preview-bound HMAC token succeeds!
                                ord_hv = _structured_or_json(
                                    await sess_c.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_hv["preview_id"],
                                            "confirmation_token": prev_hv["confirmation_token"],
                                            "high_value_confirmation_token": prev_hv["high_value_confirmation_token"],
                                        },
                                    )
                                )
                                assert ord_hv["total_amount"] == 2000.01
                                assert ord_hv["high_value_confirmed"] is True

                    # -------------------------------------------------------
                    # User D: concurrent duplicate place_order via two MCP sessions
                    # -------------------------------------------------------
                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_d['access_token']}"},
                    ) as http_d1, httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_d['access_token']}"},
                    ) as http_d2:
                        async with streamable_http_client(
                            mcp_url, http_client=http_d1, terminate_on_close=True
                        ) as (r_d1, w_d1), streamable_http_client(
                            mcp_url, http_client=http_d2, terminate_on_close=True
                        ) as (r_d2, w_d2):
                            async with ClientSession(r_d1, w_d1) as s_d1, ClientSession(r_d2, w_d2) as s_d2:
                                await s_d1.initialize()
                                await s_d2.initialize()

                                _structured_or_json(
                                    await s_d1.call_tool("add_to_cart", {"dish_id": "WD01", "quantity": 1})
                                )
                                prev_d = _structured_or_json(await s_d1.call_tool("preview_order", {}))
                                res1, res2 = await asyncio.gather(
                                    s_d1.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_d["preview_id"],
                                            "confirmation_token": prev_d["confirmation_token"],
                                        },
                                    ),
                                    s_d2.call_tool(
                                        "place_order",
                                        {
                                            "preview_id": prev_d["preview_id"],
                                            "confirmation_token": prev_d["confirmation_token"],
                                        },
                                    ),
                                )
                                successes = [r for r in (res1, res2) if not r.is_error]
                                failures = [r for r in (res1, res2) if r.is_error]
                                assert len(successes) == 1
                                assert len(failures) == 1
                                assert _extract_error_payload(failures[0])["code"] == "PREVIEW_ALREADY_USED"

                                concurrent_order_id = UUID(_structured_or_json(successes[0])["id"])

                                # Concurrent cancel vs. internal_advance_order_status
                                async def _do_cancel():
                                    return await s_d1.call_tool(
                                        "cancel_order", {"order_id": str(concurrent_order_id)}
                                    )

                                async def _do_advance():
                                    def _adv():
                                        with session_factory() as s:
                                            try:
                                                return order_service.internal_advance_order_status(
                                                    s, concurrent_order_id
                                                ).status
                                            except Exception as exc:
                                                return f"err:{getattr(exc, 'code', type(exc).__name__)}"
                                    return await asyncio.to_thread(_adv)

                                c_res, adv_res = await asyncio.gather(_do_cancel(), _do_advance())
                                if not c_res.is_error:
                                    # Cancel won -> advance must have seen terminal 'cancelled'
                                    assert adv_res == "err:INVALID_ORDER_TRANSITION"
                                else:
                                    # Advance won -> cancel must return INVALID_ORDER_TRANSITION
                                    assert adv_res == "preparing"
                                    assert _extract_error_payload(c_res)["code"] == "INVALID_ORDER_TRANSITION"

                asyncio.run(_run_all())
        finally:
            _cleanup_users(session_factory, created_user_ids)
