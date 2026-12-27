"""Tests for Phase 3.6 authenticated Checkout Preview and Order APIs."""

from __future__ import annotations

import threading
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.core.database import create_session_factory, get_db
from app.core.security import hash_token
from app.main import create_app
from app.models import (
    Allergen,
    AuthToken,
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
    UserProfileAllergen,
)
from app.repositories import order_repository
from app.services import cart_service, order_service
from app.services.cart_service import DietaryRestrictionError
from app.services.order_service import OrderConflictError


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_catalog(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="peanut", display_name="Peanut"),
            Allergen(code="gluten", display_name="Gluten"),
        ]
    )
    db_session.add_all(
        [
            Restaurant(
                id="RO01",
                name="Royal Kitchen",
                city="Bengaluru",
                cuisine="North Indian",
                description="Primary test restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.6"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=True,
            ),
        ]
    )
    db_session.add_all(
        [
            Dish(
                id="DO001",
                restaurant_id="RO01",
                name="Paneer Masala",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                price=Decimal("250.00"),
                prep_minutes=15,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DO002",
                restaurant_id="RO01",
                name="Jeera Rice",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("100.00"),
                prep_minutes=20,
                rating=Decimal("4.2"),
                is_available=True,
            ),
            Dish(
                id="DO003",
                restaurant_id="RO01",
                name="Family Feast Platter",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("2000.00"),
                prep_minutes=30,
                rating=Decimal("4.8"),
                is_available=True,
            ),
            Dish(
                id="DO004",
                restaurant_id="RO01",
                name="Truffle Thali",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("2000.01"),
                prep_minutes=30,
                rating=Decimal("4.9"),
                is_available=True,
            ),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            DishAllergen(dish_id="DO001", allergen_code="dairy"),
            DishAllergen(dish_id="DO002", allergen_code="gluten"),
        ]
    )
    db_session.commit()


def _issue_user(
    client: TestClient,
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
) -> tuple[UUID, dict[str, str]]:
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": 5000,
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return UUID(data["user_id"]), {"Authorization": f"Bearer {data['access_token']}"}


@pytest.mark.db
def test_preview_creation_empty_guard_address_override_and_eta(
    db_session: Session,
) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)

    # Unauthenticated rejected
    assert client.post("/api/checkout/preview").status_code == 401
    assert client.get("/api/orders").status_code == 401

    user_id, headers = _issue_user(client, diet="veg")

    # Empty cart rejected
    empty_resp = client.post("/api/checkout/preview", headers=headers)
    assert empty_resp.status_code == 409

    # Add two items (prep times 15 and 20 -> max 20)
    assert (
        client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": "DO001", "quantity": 2},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": "DO002", "quantity": 1},
        ).status_code
        == 200
    )

    # Default ETA fallback when delivery coordinates are absent (20 + 15 = 35)
    preview_resp = client.post(
        "/api/checkout/preview",
        headers=headers,
        json={"delivery_address": "42 MG Road, Indiranagar"},
    )
    assert preview_resp.status_code == 201, preview_resp.text
    preview = preview_resp.json()
    assert preview["subtotal"] == 600.0
    assert preview["delivery_fee"] == 0.0
    assert preview["tax_amount"] == 0.0
    assert preview["total_amount"] == 600.0
    assert preview["currency"] == "INR"
    assert preview["eta_minutes"] == 35
    assert preview["eta_source"] == "default_travel_time"
    assert preview["delivery_address"] == "42 MG Road, Indiranagar"
    assert preview["requires_high_value_confirm"] is False
    assert preview["high_value_confirmation_token"] is None

    # Profile address was NOT mutated by one-time override
    profile = db_session.get(UserProfile, user_id)
    assert profile is not None
    assert profile.delivery_address is None

    # Only SHA-256 hash stored, never plaintext token; TTL is 10 minutes
    db_preview = db_session.get(OrderPreview, UUID(preview["preview_id"]))
    assert db_preview is not None
    assert db_preview.token_hash != preview["confirmation_token"]
    assert db_preview.token_hash == hash_token(preview["confirmation_token"])
    ttl_seconds = (db_preview.expires_at - db_preview.created_at).total_seconds()
    assert ttl_seconds == pytest.approx(600, abs=1)
    assert len(db_preview.items_snapshot) == 2

    # When coordinates ARE set, Haversine ETA is used
    profile.delivery_lat = Decimal("12.935200")
    profile.delivery_lng = Decimal("77.624500")
    db_session.commit()
    geo_preview = client.post("/api/checkout/preview", headers=headers)
    assert geo_preview.status_code == 201
    geo_data = geo_preview.json()
    assert geo_data["eta_source"] == "haversine"
    assert geo_data["eta_minutes"] > 20


@pytest.mark.db
def test_preview_expiry_replay_and_invalid_confirmation_guards(
    db_session: Session,
) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)
    user_a, headers_a = _issue_user(client, diet="veg")
    _user_b, headers_b = _issue_user(client, diet="veg")

    client.post(
        "/api/cart/items",
        headers=headers_a,
        json={"dish_id": "DO002", "quantity": 1},
    )

    # Expired preview (10 min + 1s later) rejected
    t0 = datetime.now(UTC)
    created = order_service.create_preview(db_session, user_a, now=t0)
    with pytest.raises(OrderConflictError, match="expired"):
        order_service.place_order(
            db_session,
            user_a,
            preview_id=created.preview_id,
            confirmation_token=created.confirmation_token,
            now=t0 + timedelta(minutes=10, seconds=1),
        )

    # Fresh preview works once, then replay rejected
    fresh = client.post("/api/checkout/preview", headers=headers_a).json()

    # Cross-user attempt returns 404 (no existence leak)
    assert (
        client.post(
            "/api/orders",
            headers=headers_b,
            json={
                "preview_id": fresh["preview_id"],
                "confirmation_token": fresh["confirmation_token"],
            },
        ).status_code
        == 404
    )

    # Wrong token returns 404
    assert (
        client.post(
            "/api/orders",
            headers=headers_a,
            json={
                "preview_id": fresh["preview_id"],
                "confirmation_token": "wrong-token",
            },
        ).status_code
        == 404
    )

    # Client-supplied boolean / total_amount rejected strictly with 422
    assert (
        client.post(
            "/api/orders",
            headers=headers_a,
            json={
                "preview_id": fresh["preview_id"],
                "confirmation_token": fresh["confirmation_token"],
                "high_value_confirmed": True,
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/orders",
            headers=headers_a,
            json={
                "preview_id": fresh["preview_id"],
                "confirmation_token": fresh["confirmation_token"],
                "total_amount": 1.0,
            },
        ).status_code
        == 422
    )

    # Valid placement succeeds and clears cart
    placed = client.post(
        "/api/orders",
        headers=headers_a,
        json={
            "preview_id": fresh["preview_id"],
            "confirmation_token": fresh["confirmation_token"],
        },
    )
    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["status"] == "confirmed"
    assert order["total_amount"] == 100.0

    # Active cart is now empty (no active row left)
    cart_after = client.get("/api/cart", headers=headers_a).json()
    assert cart_after["id"] is None
    assert cart_after["items"] == []

    # Replaying the same preview fails with 409
    replay = client.post(
        "/api/orders",
        headers=headers_a,
        json={
            "preview_id": fresh["preview_id"],
            "confirmation_token": fresh["confirmation_token"],
        },
    )
    assert replay.status_code == 409


@pytest.mark.db
def test_price_drift_qty_availability_closed_and_allergen_invalidation(
    db_session: Session,
) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)
    user_id, headers = _issue_user(client, diet="veg", allergens=[])

    client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "DO001", "quantity": 1},
    )

    # 1. Price change invalidates stale preview even without cart.version bump
    p_price = client.post("/api/checkout/preview", headers=headers).json()
    dish = db_session.get(Dish, "DO001")
    assert dish is not None
    dish.price = Decimal("275.00")
    db_session.commit()
    resp = client.post(
        "/api/orders",
        headers=headers,
        json={
            "preview_id": p_price["preview_id"],
            "confirmation_token": p_price["confirmation_token"],
        },
    )
    assert resp.status_code == 409
    assert "changed" in resp.json()["detail"].lower()

    # Reset price & create new preview
    dish.price = Decimal("250.00")
    db_session.commit()

    # 2. Quantity change invalidates stale preview
    p_qty = client.post("/api/checkout/preview", headers=headers).json()
    cart_item_id = client.get("/api/cart", headers=headers).json()["items"][0]["id"]
    client.put(
        f"/api/cart/items/{cart_item_id}",
        headers=headers,
        json={"quantity": 2},
    )
    assert (
        client.post(
            "/api/orders",
            headers=headers,
            json={
                "preview_id": p_qty["preview_id"],
                "confirmation_token": p_qty["confirmation_token"],
            },
        ).status_code
        == 409
    )

    # 3. Dish becoming unavailable invalidates preview
    p_unavail = client.post("/api/checkout/preview", headers=headers).json()
    dish.is_available = False
    db_session.commit()
    assert (
        client.post(
            "/api/orders",
            headers=headers,
            json={
                "preview_id": p_unavail["preview_id"],
                "confirmation_token": p_unavail["confirmation_token"],
            },
        ).status_code
        == 409
    )
    dish.is_available = True
    db_session.commit()

    # 4. Restaurant closing invalidates preview
    p_closed = client.post("/api/checkout/preview", headers=headers).json()
    restaurant = db_session.get(Restaurant, "RO01")
    assert restaurant is not None
    restaurant.is_open = False
    db_session.commit()
    assert (
        client.post(
            "/api/orders",
            headers=headers,
            json={
                "preview_id": p_closed["preview_id"],
                "confirmation_token": p_closed["confirmation_token"],
            },
        ).status_code
        == 409
    )
    restaurant.is_open = True
    db_session.commit()

    # 5. Allergen restriction added post-preview is revalidated and blocks placement
    p_diet = client.post("/api/checkout/preview", headers=headers).json()
    db_session.add(UserProfileAllergen(user_id=user_id, allergen_code="dairy"))
    db_session.commit()
    with pytest.raises(DietaryRestrictionError):
        order_service.place_order(
            db_session,
            user_id,
            preview_id=UUID(p_diet["preview_id"]),
            confirmation_token=p_diet["confirmation_token"],
        )


@pytest.mark.db
def test_high_value_guardrail_boundary_and_snapshot_immutability(
    db_session: Session,
) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)

    # Exact ₹2,000.00 does NOT trigger high-value confirmation
    _u1, headers_1 = _issue_user(client, diet="jain")
    client.post(
        "/api/cart/items",
        headers=headers_1,
        json={"dish_id": "DO003", "quantity": 1},
    )
    p_2000 = client.post("/api/checkout/preview", headers=headers_1).json()
    assert p_2000["total_amount"] == 2000.0
    assert p_2000["requires_high_value_confirm"] is False
    assert p_2000["high_value_confirmation_token"] is None
    o_2000 = client.post(
        "/api/orders",
        headers=headers_1,
        json={
            "preview_id": p_2000["preview_id"],
            "confirmation_token": p_2000["confirmation_token"],
        },
    )
    assert o_2000.status_code == 201
    assert o_2000.json()["high_value_confirmed"] is False
    assert o_2000.json()["high_value_confirmed_at"] is None

    # ₹2,000.01 DOES require explicit second confirmation token
    _u2, headers_2 = _issue_user(client, diet="jain")
    client.post(
        "/api/cart/items",
        headers=headers_2,
        json={"dish_id": "DO004", "quantity": 1},
    )
    p_hv = client.post("/api/checkout/preview", headers=headers_2).json()
    assert p_hv["total_amount"] == 2000.01
    assert p_hv["requires_high_value_confirm"] is True
    assert p_hv["high_value_confirmation_token"] is not None

    # Missing high_value_confirmation_token rejects with 409 AND rolls back claim
    missing_hv = client.post(
        "/api/orders",
        headers=headers_2,
        json={
            "preview_id": p_hv["preview_id"],
            "confirmation_token": p_hv["confirmation_token"],
        },
    )
    assert missing_hv.status_code == 409
    db_preview = db_session.get(OrderPreview, UUID(p_hv["preview_id"]))
    assert db_preview is not None
    assert db_preview.consumed_at is None

    # Wrong high_value_confirmation_token also leaves preview unconsumed
    wrong_hv = client.post(
        "/api/orders",
        headers=headers_2,
        json={
            "preview_id": p_hv["preview_id"],
            "confirmation_token": p_hv["confirmation_token"],
            "high_value_confirmation_token": "hv_bad",
        },
    )
    assert wrong_hv.status_code == 409
    db_session.refresh(db_preview)
    assert db_preview.consumed_at is None

    # Retry with valid high_value_confirmation_token succeeds!
    ok_hv = client.post(
        "/api/orders",
        headers=headers_2,
        json={
            "preview_id": p_hv["preview_id"],
            "confirmation_token": p_hv["confirmation_token"],
            "high_value_confirmation_token": p_hv["high_value_confirmation_token"],
        },
    )
    assert ok_hv.status_code == 201, ok_hv.text
    order_data = ok_hv.json()
    assert order_data["high_value_confirmed"] is True
    assert order_data["high_value_confirmed_at"] is not None

    # Mutate live catalog price/name; historical order snapshot remains immutable
    dish_hv = db_session.get(Dish, "DO004")
    assert dish_hv is not None
    dish_hv.name = "Renamed Truffle Thali"
    dish_hv.price = Decimal("2999.00")
    db_session.commit()

    fetched = client.get(f"/api/orders/{order_data['id']}", headers=headers_2).json()
    assert fetched["total_amount"] == 2000.01
    assert fetched["items"][0]["dish_name"] == "Truffle Thali"
    assert fetched["items"][0]["unit_price"] == 2000.01


@pytest.mark.db
def test_order_rollback_on_failure_and_tracking_cancellation_ownership(
    db_session: Session,
) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)
    user_a, headers_a = _issue_user(client, diet="veg")
    _user_b, headers_b = _issue_user(client, diet="veg")

    client.post(
        "/api/cart/items",
        headers=headers_a,
        json={"dish_id": "DO002", "quantity": 2},
    )
    preview = client.post("/api/checkout/preview", headers=headers_a).json()

    # Forced failure mid-transaction rolls back preview claim, order, and cart
    with (
        patch.object(
            order_repository,
            "create_order_items",
            side_effect=RuntimeError("boom"),
        ),
        pytest.raises(RuntimeError, match="boom"),
    ):
        order_service.place_order(
            db_session,
            user_a,
            preview_id=UUID(preview["preview_id"]),
            confirmation_token=preview["confirmation_token"],
        )

    db_preview = db_session.get(OrderPreview, UUID(preview["preview_id"]))
    assert db_preview is not None
    assert db_preview.consumed_at is None
    assert db_session.scalar(select(func.count(Order.id))) == 0
    assert client.get("/api/cart", headers=headers_a).json()["subtotal"] == 200.0

    # Place normally now
    order_id = client.post(
        "/api/orders",
        headers=headers_a,
        json={
            "preview_id": preview["preview_id"],
            "confirmation_token": preview["confirmation_token"],
        },
    ).json()["id"]

    # Ownership enforcement on list, detail, track, cancel
    assert client.get("/api/orders", headers=headers_b).json()["total"] == 0
    assert client.get(f"/api/orders/{order_id}", headers=headers_b).status_code == 404
    assert (
        client.get(f"/api/orders/{order_id}/track", headers=headers_b).status_code
        == 404
    )
    assert (
        client.post(f"/api/orders/{order_id}/cancel", headers=headers_b).status_code
        == 404
    )

    # List & tracking for owner
    listed = client.get("/api/orders", headers=headers_a).json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == order_id

    track_before = client.get(f"/api/orders/{order_id}/track", headers=headers_a).json()
    assert track_before["status"] == "confirmed"
    assert track_before["can_cancel"] is True
    assert len(track_before["timeline"]) == 4

    # Cancellation succeeds while confirmed & is idempotent when repeated
    cancelled = client.post(
        f"/api/orders/{order_id}/cancel",
        headers=headers_a,
        json={"reason": "Changed my mind"},
    )
    assert cancelled.status_code == 200
    c_data = cancelled.json()
    assert c_data["status"] == "cancelled"
    assert c_data["cancellation_reason"] == "Changed my mind"
    assert c_data["cancelled_at"] is not None

    cancelled_again = client.post(
        f"/api/orders/{order_id}/cancel",
        headers=headers_a,
        json={"reason": "Ignored on retry"},
    )
    assert cancelled_again.status_code == 200
    assert cancelled_again.json()["cancelled_at"] == c_data["cancelled_at"]
    assert cancelled_again.json()["cancellation_reason"] == "Changed my mind"

    track_after = client.get(f"/api/orders/{order_id}/track", headers=headers_a).json()
    assert track_after["status"] == "cancelled"
    assert track_after["can_cancel"] is False
    assert [step["status"] for step in track_after["timeline"]] == [
        "confirmed",
        "cancelled",
    ]

    # Orders beyond confirmed cannot be cancelled
    client.post(
        "/api/cart/items",
        headers=headers_a,
        json={"dish_id": "DO002", "quantity": 1},
    )
    p2 = client.post("/api/checkout/preview", headers=headers_a).json()
    o2_id = client.post(
        "/api/orders",
        headers=headers_a,
        json={
            "preview_id": p2["preview_id"],
            "confirmation_token": p2["confirmation_token"],
        },
    ).json()["id"]
    db_o2 = db_session.get(Order, UUID(o2_id))
    assert db_o2 is not None
    db_o2.status = "preparing"
    db_o2.updated_at = db_o2.created_at + timedelta(seconds=1)
    db_session.commit()

    deny_cancel = client.post(f"/api/orders/{o2_id}/cancel", headers=headers_a)
    assert deny_cancel.status_code == 409


@pytest.mark.db
def test_concurrent_duplicate_order_placement_creates_single_order(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    rest_id = "RO_CONC"
    dish_id = "DO_CONC"
    user_id: UUID | None = None

    # Commit fixture rows so two independent PostgreSQL connections see them.
    with session_factory() as setup_session:
        setup_session.add(
            Restaurant(
                id=rest_id,
                name="Concurrent Bistro",
                city="Bengaluru",
                cuisine="Indian",
                description="Concurrency test restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.5"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=True,
            )
        )
        setup_session.add(
            Dish(
                id=dish_id,
                restaurant_id=rest_id,
                name="Thali",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("300.00"),
                prep_minutes=15,
                rating=Decimal("4.5"),
                is_available=True,
            )
        )
        user = User(role="eval_user", is_eval_user=True, is_active=True)
        setup_session.add(user)
        setup_session.flush()
        user_id = user.id
        setup_session.add(UserProfile(user_id=user.id, diet="veg", city="Bengaluru"))
        setup_session.commit()

    try:
        assert user_id is not None
        with session_factory() as s:
            cart_service.add_item(s, user_id, dish_id=dish_id, quantity=1)
        with session_factory() as s:
            preview = order_service.create_preview(s, user_id)

        barrier = threading.Barrier(2)
        results: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            with session_factory() as worker_session:
                barrier.wait(timeout=5)
                try:
                    order_service.place_order(
                        worker_session,
                        user_id,
                        preview_id=preview.preview_id,
                        confirmation_token=preview.confirmation_token,
                    )
                    outcome = "ok"
                except OrderConflictError:
                    outcome = "conflict"
                with lock:
                    results.append(outcome)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert sorted(results) == ["conflict", "ok"]
        with session_factory() as verify_session:
            order_count = verify_session.scalar(
                select(func.count(Order.id)).where(Order.user_id == user_id)
            )
            assert order_count == 1
    finally:
        # Clean up committed rows in FK-safe order.
        with session_factory() as cleanup:
            if user_id is not None:
                order_ids = list(
                    cleanup.scalars(select(Order.id).where(Order.user_id == user_id))
                )
                if order_ids:
                    cleanup.execute(
                        delete(OrderItem).where(OrderItem.order_id.in_(order_ids))
                    )
                cleanup.execute(delete(Order).where(Order.user_id == user_id))
                cleanup.execute(
                    delete(OrderPreview).where(OrderPreview.user_id == user_id)
                )
                cart_ids = list(
                    cleanup.scalars(select(Cart.id).where(Cart.user_id == user_id))
                )
                if cart_ids:
                    cleanup.execute(delete(CartItem).where(CartItem.cart_id.in_(cart_ids)))
                cleanup.execute(delete(Cart).where(Cart.user_id == user_id))
                cleanup.execute(delete(AuthToken).where(AuthToken.user_id == user_id))
                cleanup.execute(
                    delete(UserProfileAllergen).where(
                        UserProfileAllergen.user_id == user_id
                    )
                )
                cleanup.execute(
                    delete(UserProfile).where(UserProfile.user_id == user_id)
                )
                cleanup.execute(delete(User).where(User.id == user_id))
            cleanup.execute(delete(Dish).where(Dish.id == dish_id))
            cleanup.execute(delete(Restaurant).where(Restaurant.id == rest_id))
            cleanup.commit()
