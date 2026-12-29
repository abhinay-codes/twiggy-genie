"""Phase 5.2 protocol-level tests for read-only MCP tools on real PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import time as dt_time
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
from app.mcp.tools import ALL_TOOL_NAMES, READ_TOOL_NAMES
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
    # MCP SDK prefixes ToolError messages with `Error executing tool <name>: `.
    idx = raw.find("{")
    assert idx != -1, f"Expected JSON error payload, got: {raw!r}"
    return json.loads(raw[idx:])


def _structured_or_json(result) -> dict:
    assert result.is_error is False, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


@contextmanager
def _seed_catalog_fixture(test_engine: Engine):
    session_factory = create_session_factory(test_engine)
    inserted_allergens: list[str] = []
    rest_ids = ["MR01", "MR02", "MR03", "MR04"]
    dish_ids = ["MD01", "MD02", "MD03", "MD04", "MD05", "MD06"]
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
                        id="MR01",
                        name="Green Leaf Bengaluru",
                        city="Bengaluru",
                        cuisine="South Indian",
                        description="Fresh vegetarian kitchen.",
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
                        id="MR02",
                        name="Midnight Spice",
                        city="Bengaluru",
                        cuisine="North Indian",
                        description="Late-night curries (currently closed).",
                        lat=Decimal("12.935200"),
                        lng=Decimal("77.624500"),
                        rating=Decimal("4.2"),
                        open_time=dt_time(18, 0),
                        close_time=dt_time(23, 0),
                        is_open=False,
                        is_active=True,
                        price_band=3,
                    ),
                    Restaurant(
                        id="MR03",
                        name="Coastal Bite",
                        city="Mumbai",
                        cuisine="Seafood",
                        description="Coastal plates.",
                        lat=Decimal("19.076000"),
                        lng=Decimal("72.877700"),
                        rating=Decimal("4.8"),
                        open_time=dt_time(11, 0),
                        close_time=dt_time(23, 0),
                        is_open=True,
                        is_active=True,
                        price_band=4,
                    ),
                    Restaurant(
                        id="MR04",
                        name="Hidden Bistro",
                        city="Bengaluru",
                        cuisine="Italian",
                        description="Inactive restaurant.",
                        lat=Decimal("12.900000"),
                        lng=Decimal("77.600000"),
                        rating=Decimal("4.9"),
                        open_time=dt_time(10, 0),
                        close_time=dt_time(22, 0),
                        is_open=True,
                        is_active=False,
                        price_band=1,
                    ),
                ]
            )
            s.flush()

            s.add_all(
                [
                    Dish(
                        id="MD01",
                        restaurant_id="MR01",
                        name="Jain Masala Dosa",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=1,
                        price=Decimal("180.00"),
                        prep_minutes=15,
                        rating=Decimal("4.7"),
                        is_available=True,
                    ),
                    Dish(
                        id="MD02",
                        restaurant_id="MR01",
                        name="Peanut Paneer Curry",
                        veg_type="veg",
                        jain_friendly=True,  # Intentionally Jain AND contains peanut!
                        spice_level=3,
                        price=Decimal("320.00"),
                        prep_minutes=20,
                        rating=Decimal("4.5"),
                        is_available=True,
                    ),
                    Dish(
                        id="MD03",
                        restaurant_id="MR01",
                        name="Egg Pepper Roast",
                        veg_type="egg",
                        jain_friendly=False,
                        spice_level=4,
                        price=Decimal("240.00"),
                        prep_minutes=18,
                        rating=Decimal("4.3"),
                        is_available=True,
                    ),
                    Dish(
                        id="MD04",
                        restaurant_id="MR01",
                        name="Chicken Biryani",
                        veg_type="nonveg",
                        jain_friendly=False,
                        spice_level=5,
                        price=Decimal("410.00"),
                        prep_minutes=30,
                        rating=Decimal("4.8"),
                        is_available=True,
                    ),
                    Dish(
                        id="MD05",
                        restaurant_id="MR01",
                        name="Sold Out Soup",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=0,
                        price=Decimal("120.00"),
                        prep_minutes=10,
                        rating=Decimal("4.0"),
                        is_available=False,
                    ),
                    Dish(
                        id="MD06",
                        restaurant_id="MR02",
                        name="Closed Kitchen Dal",
                        veg_type="veg",
                        jain_friendly=True,
                        spice_level=2,
                        price=Decimal("260.00"),
                        prep_minutes=20,
                        rating=Decimal("4.4"),
                        is_available=True,
                    ),
                ]
            )
            s.flush()
            s.add_all(
                [
                    DishAllergen(dish_id="MD02", allergen_code="peanut"),
                    DishAllergen(dish_id="MD02", allergen_code="dairy"),
                    DishAllergen(dish_id="MD03", allergen_code="egg"),
                ]
            )
            s.commit()
            committed = True

        yield inserted_allergens
    finally:
        if committed:
            with session_factory() as cleanup:
                for did in dish_ids:
                    row = cleanup.get(Dish, did)
                    if row is not None:
                        cleanup.delete(row)
                cleanup.flush()
                for rid in rest_ids:
                    row = cleanup.get(Restaurant, rid)
                    if row is not None:
                        cleanup.delete(row)
                cleanup.flush()
                for code in inserted_allergens:
                    row = cleanup.get(Allergen, code)
                    if row is not None:
                        cleanup.delete(row)
                cleanup.commit()


# ---------------------------------------------------------------------------
# Direct fail-closed & duplicate-registration checks (no DB required)
# ---------------------------------------------------------------------------


def test_direct_tool_calls_fail_closed_without_mcp_context() -> None:
    server = create_mcp_server()
    calls = [
        ("search_restaurants", {}),
        ("get_menu", {"restaurant_id": "R001"}),
        ("view_cart", {}),
        ("track_order", {"order_id": "00000000-0000-0000-0000-000000000001"}),
    ]
    for name, args in calls:
        with pytest.raises(ToolError) as exc_info:
            asyncio.run(server.call_tool(name, args))
        text = str(exc_info.value)
        assert "AUTHENTICATION_FAILED" in text


def test_repeated_create_app_does_not_duplicate_tools() -> None:
    app1 = create_app()
    app2 = create_app()
    tools1 = asyncio.run(app1.state.mcp_runtime.server.list_tools())
    tools2 = asyncio.run(app2.state.mcp_runtime.server.list_tools())
    assert sorted(t.name for t in tools1) == sorted(ALL_TOOL_NAMES)
    assert sorted(t.name for t in tools2) == sorted(ALL_TOOL_NAMES)


# ---------------------------------------------------------------------------
# Full official MCP Python client integration tests against PostgreSQL
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_mcp_read_tools_discovery_filters_isolation_and_errors(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    user_a: dict | None = None
    user_b: dict | None = None

    with _seed_catalog_fixture(test_engine):
        application = _create_app_with_engine(test_engine)
        try:
            with _run_live_uvicorn(application) as base_url:
                with httpx2.Client(base_url=base_url) as rest:
                    # Provision two isolated eval users (register each immediately)
                    ra = rest.post(
                        "/api/eval/token",
                        json={
                            "diet": "veg",
                            "allergens": ["peanut"],
                            "city": "Bengaluru",
                            "budget": 300,
                        },
                    )
                    assert ra.status_code == 201, ra.text
                    user_a = ra.json()
                    rb = rest.post(
                        "/api/eval/token",
                        json={
                            "diet": "jain",
                            "allergens": [],
                            "city": "Mumbai",
                            "budget": 1000,
                        },
                    )
                    assert rb.status_code == 201, rb.text
                    user_b = rb.json()

                    # User A adds 2x MD01 (2 * 180 = 360 > 300 budget) via REST
                    add_resp = rest.post(
                        "/api/cart/items",
                        headers={"Authorization": f"Bearer {user_a['access_token']}"},
                        json={"dish_id": "MD01", "quantity": 2},
                    )
                    assert add_resp.status_code == 200, add_resp.text

                    # User A previews and places an order via REST
                    prev_resp = rest.post(
                        "/api/checkout/preview",
                        headers={"Authorization": f"Bearer {user_a['access_token']}"},
                        json={},
                    )
                    assert prev_resp.status_code == 201, prev_resp.text
                    prev = prev_resp.json()

                    order_resp = rest.post(
                        "/api/orders",
                        headers={"Authorization": f"Bearer {user_a['access_token']}"},
                        json={
                            "preview_id": prev["preview_id"],
                            "confirmation_token": prev["confirmation_token"],
                        },
                    )
                    assert order_resp.status_code == 201, order_resp.text
                    order_a_id = order_resp.json()["id"]

                    # User A adds 1x MD01 again so view_cart shows non-empty cart for A
                    add_again = rest.post(
                        "/api/cart/items",
                        headers={"Authorization": f"Bearer {user_a['access_token']}"},
                        json={"dish_id": "MD01", "quantity": 2},
                    )
                    assert add_again.status_code == 200, add_again.text

                    # User B adds 1x MD02 (320 <= 1000) so A and B have distinct carts
                    add_b = rest.post(
                        "/api/cart/items",
                        headers={"Authorization": f"Bearer {user_b['access_token']}"},
                        json={"dish_id": "MD02", "quantity": 1},
                    )
                    assert add_b.status_code == 200, add_b.text

                mcp_url = f"{base_url}{MCP_ENDPOINT_PATH}"

                async def _run_mcp_checks() -> None:
                    # ---- User A session ----
                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_a['access_token']}"},
                    ) as http_a:
                        async with streamable_http_client(
                            mcp_url, http_client=http_a, terminate_on_close=True
                        ) as (r_a, w_a):
                            async with ClientSession(r_a, w_a) as sess_a:
                                await sess_a.initialize()

                                # A. Discovery (all 8 tools registered; original 4 read tools present)
                                tools_res = await sess_a.list_tools()
                                by_name = {t.name: t for t in tools_res.tools}
                                assert sorted(by_name.keys()) == sorted(ALL_TOOL_NAMES)
                                assert set(READ_TOOL_NAMES).issubset(by_name.keys())
                                for tool in tools_res.tools:
                                    assert tool.description and len(tool.description) > 20
                                    assert tool.input_schema["type"] == "object"
                                # No tool accepts user_id
                                for tool in tools_res.tools:
                                    assert "user_id" not in tool.input_schema.get("properties", {})

                                # B. search_restaurants
                                sr_city = _structured_or_json(
                                    await sess_a.call_tool("search_restaurants", {"city": "  bengaluru  "})
                                )
                                assert [r["id"] for r in sr_city["items"]] == ["MR01", "MR02"]
                                assert sr_city["total"] == 2  # MR04 inactive excluded, MR02 closed included

                                sr_cuisine = _structured_or_json(
                                    await sess_a.call_tool("search_restaurants", {"cuisine": "Seafood"})
                                )
                                assert [r["id"] for r in sr_cuisine["items"]] == ["MR03"]

                                sr_filter = _structured_or_json(
                                    await sess_a.call_tool(
                                        "search_restaurants",
                                        {"min_rating": 4.5, "price_band": 2, "is_open": True},
                                    )
                                )
                                assert [r["id"] for r in sr_filter["items"]] == ["MR01"]

                                sr_page = _structured_or_json(
                                    await sess_a.call_tool(
                                        "search_restaurants",
                                        {"sort_by": "rating", "sort_order": "desc", "limit": 1, "offset": 1},
                                    )
                                )
                                assert sr_page["total"] == 3
                                assert len(sr_page["items"]) == 1
                                assert sr_page["items"][0]["id"] == "MR01"

                                sr_empty = _structured_or_json(
                                    await sess_a.call_tool("search_restaurants", {"city": "Atlantis"})
                                )
                                assert sr_empty["items"] == []
                                assert sr_empty["total"] == 0

                                sr_bad = await sess_a.call_tool("search_restaurants", {"min_rating": 9.9})
                                assert sr_bad.is_error is True

                                # C. get_menu
                                gm_all = _structured_or_json(
                                    await sess_a.call_tool("get_menu", {"restaurant_id": "MR01"})
                                )
                                assert gm_all["total"] == 4  # MD05 unavailable excluded
                                assert "MD05" not in [d["id"] for d in gm_all["items"]]

                                gm_jain = _structured_or_json(
                                    await sess_a.call_tool("get_menu", {"restaurant_id": "MR01", "jain_friendly": True})
                                )
                                # Jain-friendly does NOT automatically exclude peanut dish MD02!
                                assert sorted(d["id"] for d in gm_jain["items"]) == ["MD01", "MD02"]

                                gm_jain_no_peanut = _structured_or_json(
                                    await sess_a.call_tool(
                                        "get_menu",
                                        {
                                            "restaurant_id": "MR01",
                                            "jain_friendly": True,
                                            "exclude_allergen": ["peanut"],
                                        },
                                    )
                                )
                                assert [d["id"] for d in gm_jain_no_peanut["items"]] == ["MD01"]

                                gm_veg = _structured_or_json(
                                    await sess_a.call_tool("get_menu", {"restaurant_id": "MR01", "veg_type": "egg"})
                                )
                                assert [d["id"] for d in gm_veg["items"]] == ["MD03"]

                                gm_spice_price = _structured_or_json(
                                    await sess_a.call_tool(
                                        "get_menu",
                                        {
                                            "restaurant_id": "MR01",
                                            "min_spice": 1,
                                            "max_spice": 4,
                                            "min_price": 170,
                                            "max_price": 250,
                                        },
                                    )
                                )
                                assert sorted(d["id"] for d in gm_spice_price["items"]) == ["MD01", "MD03"]

                                gm_page = _structured_or_json(
                                    await sess_a.call_tool(
                                        "get_menu",
                                        {"restaurant_id": "MR01", "sort_by": "price", "sort_order": "asc", "limit": 2, "offset": 1},
                                    )
                                )
                                assert gm_page["total"] == 4
                                assert [d["id"] for d in gm_page["items"]] == ["MD03", "MD02"]

                                gm_unknown_allergen = _extract_error_payload(
                                    await sess_a.call_tool(
                                        "get_menu",
                                        {"restaurant_id": "MR01", "exclude_allergen": ["kryptonite"]},
                                    )
                                )
                                assert gm_unknown_allergen["code"] == "UNKNOWN_ALLERGEN"

                                gm_bad_spice_range = _extract_error_payload(
                                    await sess_a.call_tool(
                                        "get_menu",
                                        {"restaurant_id": "MR01", "min_spice": 4, "max_spice": 1},
                                    )
                                )
                                assert gm_bad_spice_range["code"] == "INVALID_ARGUMENT"

                                gm_missing_rest = _extract_error_payload(
                                    await sess_a.call_tool("get_menu", {"restaurant_id": "NOPE"})
                                )
                                assert gm_missing_rest["code"] == "RESTAURANT_NOT_FOUND"

                                # D. view_cart for User A (budget exceeded non-blocking!)
                                cart_a = _structured_or_json(await sess_a.call_tool("view_cart", {}))
                                assert cart_a["restaurant_id"] == "MR01"
                                assert cart_a["subtotal"] == 360.0
                                assert cart_a["exceeds_budget"] is True
                                assert cart_a["budget_remaining"] == -60.0
                                assert [i["dish_id"] for i in cart_a["items"]] == ["MD01"]

                                # Reject untrusted user_id argument on view_cart
                                bad_vc = await sess_a.call_tool("view_cart", {"user_id": user_b["user_id"]})
                                # Note: extra params may be ignored or rejected depending on schema validation;
                                # verify returned cart is STILL strictly User A's cart!
                                if not bad_vc.is_error:
                                    vc_data = _structured_or_json(bad_vc)
                                    assert [i["dish_id"] for i in vc_data["items"]] == ["MD01"]

                                # E. track_order for User A (valid + unknown)
                                track_a = _structured_or_json(
                                    await sess_a.call_tool("track_order", {"order_id": order_a_id})
                                )
                                assert track_a["order_id"] == order_a_id
                                assert track_a["status"] == "confirmed"
                                assert track_a["can_cancel"] is True
                                assert [s["status"] for s in track_a["timeline"]] == [
                                    "confirmed",
                                    "preparing",
                                    "out_for_delivery",
                                    "delivered",
                                ]
                                assert track_a["timeline"][0]["reached"] is True
                                assert track_a["timeline"][0]["current"] is True

                                track_missing = _extract_error_payload(
                                    await sess_a.call_tool(
                                        "track_order",
                                        {"order_id": "00000000-0000-0000-0000-000000000099"},
                                    )
                                )
                                assert track_missing["code"] == "ORDER_NOT_FOUND"

                    # ---- User B session (cross-user isolation + empty cart check) ----
                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_b['access_token']}"},
                    ) as http_b:
                        async with streamable_http_client(
                            mcp_url, http_client=http_b, terminate_on_close=True
                        ) as (r_b, w_b):
                            async with ClientSession(r_b, w_b) as sess_b:
                                await sess_b.initialize()

                                cart_b = _structured_or_json(await sess_b.call_tool("view_cart", {}))
                                assert cart_b["subtotal"] == 320.0
                                assert cart_b["exceeds_budget"] is False
                                assert cart_b["budget_remaining"] == 680.0
                                assert [i["dish_id"] for i in cart_b["items"]] == ["MD02"]

                                # Cross-user track_order denial
                                cross_track = _extract_error_payload(
                                    await sess_b.call_tool("track_order", {"order_id": order_a_id})
                                )
                                assert cross_track["code"] == "ORDER_NOT_FOUND"

                    # Clear User B's cart via REST and verify empty cart via MCP
                    async with httpx2.AsyncClient(base_url=base_url) as raw:
                        clr = await raw.delete(
                            "/api/cart",
                            headers={"Authorization": f"Bearer {user_b['access_token']}"},
                        )
                        assert clr.status_code == 200

                    async with httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {user_b['access_token']}"},
                    ) as http_b2:
                        async with streamable_http_client(
                            mcp_url, http_client=http_b2, terminate_on_close=True
                        ) as (r_b2, w_b2):
                            async with ClientSession(r_b2, w_b2) as sess_b2:
                                await sess_b2.initialize()
                                empty_b = _structured_or_json(await sess_b2.call_tool("view_cart", {}))
                                assert empty_b["items"] == []
                                assert empty_b["subtotal"] == 0.0
                                assert empty_b["restaurant_id"] is None
                                assert empty_b["exceeds_budget"] is False
                                assert empty_b["budget_remaining"] == 1000.0

                asyncio.run(_run_mcp_checks())
        finally:
            user_ids = [UUID(item["user_id"]) for item in (user_a, user_b) if item is not None]
            if user_ids:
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
