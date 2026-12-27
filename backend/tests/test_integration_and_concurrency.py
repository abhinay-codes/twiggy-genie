"""Phase 3.7 end-to-end integration and real PostgreSQL concurrency tests."""

from __future__ import annotations

import threading
from collections.abc import Generator
from datetime import time
from decimal import Decimal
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
from app.services import auth_service, cart_service, order_service
from app.services.auth_service import AuthenticationError
from app.services.cart_service import CartConflictError
from app.services.order_service import OrderConflictError


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_journey_catalog(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="egg", display_name="Egg"),
            Allergen(code="peanut", display_name="Peanut"),
            Allergen(code="shellfish", display_name="Shellfish"),
        ]
    )
    db_session.add(
        Restaurant(
            id="RI01",
            name="Integration Kitchen",
            city="Bengaluru",
            cuisine="Multi-Cuisine",
            description="End-to-end journey test restaurant.",
            lat=Decimal("12.971600"),
            lng=Decimal("77.594600"),
            rating=Decimal("4.7"),
            open_time=time(9, 0),
            close_time=time(23, 0),
            is_open=True,
            price_band=2,
            is_active=True,
        )
    )
    db_session.add_all(
        [
            Dish(
                id="DI001",
                restaurant_id="RI01",
                name="Jain Dal Tadka",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("220.00"),
                prep_minutes=15,
                rating=Decimal("4.6"),
                is_available=True,
            ),
            Dish(
                id="DI002",
                restaurant_id="RI01",
                name="Paneer Makhani",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                price=Decimal("280.00"),
                prep_minutes=20,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DI003",
                restaurant_id="RI01",
                name="Egg Curry",
                veg_type="egg",
                jain_friendly=False,
                spice_level=3,
                price=Decimal("260.00"),
                prep_minutes=20,
                rating=Decimal("4.3"),
                is_available=True,
            ),
            Dish(
                id="DI004",
                restaurant_id="RI01",
                name="Prawn Masala",
                veg_type="nonveg",
                jain_friendly=False,
                spice_level=4,
                price=Decimal("450.00"),
                prep_minutes=25,
                rating=Decimal("4.8"),
                is_available=True,
            ),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            DishAllergen(dish_id="DI001", allergen_code="peanut"),
            DishAllergen(dish_id="DI002", allergen_code="dairy"),
            DishAllergen(dish_id="DI003", allergen_code="egg"),
            DishAllergen(dish_id="DI004", allergen_code="shellfish"),
        ]
    )
    db_session.commit()


@pytest.mark.db
@pytest.mark.parametrize(
    ("diet", "allergens", "allowed_dish_id", "blocked_dish_id"),
    [
        ("veg", ["dairy"], "DI001", "DI002"),
        ("jain", [], "DI001", "DI002"),
        ("jain", ["peanut"], None, "DI001"),
        ("eggetarian", [], "DI003", "DI004"),
        ("nonveg", ["shellfish"], "DI003", "DI004"),
    ],
)
def test_complete_user_journey_across_diets_and_allergens(
    db_session: Session,
    diet: str,
    allergens: list[str],
    allowed_dish_id: str | None,
    blocked_dish_id: str,
) -> None:
    _seed_journey_catalog(db_session)
    client = _client_for_session(db_session)

    # 1. Request eval token
    token_resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens,
            "city": "Bengaluru",
            "budget": 1000,
        },
    )
    assert token_resp.status_code == 201, token_resp.text
    token_data = token_resp.json()
    raw_token = token_data["access_token"]
    user_id = token_data["user_id"]
    headers = {"Authorization": f"Bearer {raw_token}"}

    # Verify plaintext token was never persisted
    stored_token = db_session.scalar(
        select(AuthToken).where(AuthToken.user_id == UUID(user_id))
    )
    assert stored_token is not None
    assert stored_token.token_hash != raw_token
    assert stored_token.token_hash == hash_token(raw_token)

    # 2-3. Authenticate & retrieve profile
    profile_resp = client.get(f"/api/profiles/{user_id}", headers=headers)
    assert profile_resp.status_code == 200
    assert profile_resp.json()["diet"] == diet
    assert profile_resp.json()["allergens"] == sorted(allergens)
    assert profile_resp.json()["updated_at"].endswith("Z")

    # 4. Browse restaurants
    rest_resp = client.get("/api/restaurants", params={"city": "Bengaluru"})
    assert rest_resp.status_code == 200
    assert any(r["id"] == "RI01" for r in rest_resp.json()["items"])

    # 5. Browse menu
    menu_resp = client.get("/api/restaurants/RI01/menu")
    assert menu_resp.status_code == 200
    assert menu_resp.json()["total"] == 4

    # Blocked dish rejected at add-to-cart
    blocked = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": blocked_dish_id, "quantity": 1},
    )
    assert blocked.status_code == 400

    if allowed_dish_id is None:
        return

    # 6. Add valid dish to cart
    add_resp = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": allowed_dish_id, "quantity": 1},
    )
    assert add_resp.status_code == 200
    assert add_resp.json()["updated_at"].endswith("Z")
    item_id = add_resp.json()["items"][0]["id"]

    # 7. Retrieve cart
    get_cart_resp = client.get("/api/cart", headers=headers)
    assert get_cart_resp.status_code == 200
    assert get_cart_resp.json()["items"][0]["dish_id"] == allowed_dish_id

    # 8. Update quantity
    upd_resp = client.put(
        f"/api/cart/items/{item_id}",
        headers=headers,
        json={"quantity": 2, "expected_version": get_cart_resp.json()["version"]},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["items"][0]["quantity"] == 2

    # 9. Generate order preview
    prev_resp = client.post("/api/checkout/preview", headers=headers)
    assert prev_resp.status_code == 201
    preview = prev_resp.json()
    assert preview["expires_at"].endswith("Z")
    assert preview["created_at"].endswith("Z")

    # 10-11. Place order (including high-value token if ever needed)
    place_body: dict[str, object] = {
        "preview_id": preview["preview_id"],
        "confirmation_token": preview["confirmation_token"],
    }
    if preview["requires_high_value_confirm"]:
        place_body["high_value_confirmation_token"] = preview[
            "high_value_confirmation_token"
        ]
    order_resp = client.post("/api/orders", headers=headers, json=place_body)
    assert order_resp.status_code == 201, order_resp.text
    order = order_resp.json()
    order_id = order["id"]
    assert order["status"] == "confirmed"
    assert order["created_at"].endswith("Z")

    # 12. Retrieve order detail
    detail_resp = client.get(f"/api/orders/{order_id}", headers=headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["id"] == order_id

    # 13. Track order
    track_resp = client.get(f"/api/orders/{order_id}/track", headers=headers)
    assert track_resp.status_code == 200
    assert track_resp.json()["status"] == "confirmed"
    assert track_resp.json()["can_cancel"] is True

    # 14. Cancel order while confirmed
    cancel_resp = client.post(
        f"/api/orders/{order_id}/cancel",
        headers=headers,
        json={"reason": "Journey test cancellation"},
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"
    assert cancel_resp.json()["cancelled_at"].endswith("Z")

    # 15. Cart is empty/checked out after successful placement
    cart_after = client.get("/api/cart", headers=headers)
    assert cart_after.status_code == 200
    assert cart_after.json()["id"] is None
    assert cart_after.json()["items"] == []

    # Revoke token and confirm it is rejected afterward
    revoke_resp = client.post("/api/auth/revoke", headers=headers)
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["revoked_at"].endswith("Z")
    assert client.get(f"/api/profiles/{user_id}", headers=headers).status_code == 401


@pytest.mark.db
def test_real_postgres_concurrency_token_cart_checkout_and_cancel(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    rest_id = "RI_CONC"
    dish_id = "DI_CONC"
    user_id: UUID | None = None

    with session_factory() as setup:
        setup.add(
            Restaurant(
                id=rest_id,
                name="Concurrency Grill",
                city="Bengaluru",
                cuisine="Indian",
                description="Real PostgreSQL concurrency test restaurant.",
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
        setup.add(
            Dish(
                id=dish_id,
                restaurant_id=rest_id,
                name="Combo Bowl",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("250.00"),
                prep_minutes=15,
                rating=Decimal("4.5"),
                is_available=True,
            )
        )
        setup.commit()

    try:
        # 1. Simultaneous token authentication (both succeed cleanly)
        from app.schemas.auth import EvalTokenRequest

        with session_factory() as s:
            issued = auth_service.issue_eval_token(
                s,
                EvalTokenRequest(
                    diet="veg",
                    allergens=[],
                    city="Bengaluru",
                    budget=5000,
                ),
            )
        user_id = issued.user_id

        auth_barrier = threading.Barrier(2)
        auth_results: list[str] = []
        lock = threading.Lock()

        def auth_worker() -> None:
            with session_factory() as ws:
                auth_barrier.wait(timeout=5)
                au = auth_service.authenticate_bearer_token(ws, issued.access_token)
                with lock:
                    auth_results.append(str(au.user_id))

        t1 = threading.Thread(target=auth_worker)
        t2 = threading.Thread(target=auth_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert auth_results == [str(user_id), str(user_id)]

        # 2. Simultaneous cart mutations (no lost update: 1 + 2 + 3 = 6)
        with session_factory() as s:
            cart_service.add_item(s, user_id, dish_id=dish_id, quantity=1)

        cart_barrier = threading.Barrier(2)
        cart_errors: list[str] = []

        def cart_add_worker(qty: int) -> None:
            with session_factory() as ws:
                cart_barrier.wait(timeout=5)
                try:
                    cart_service.add_item(ws, user_id, dish_id=dish_id, quantity=qty)
                except Exception as exc:  # pragma: no cover - diagnostic capture
                    with lock:
                        cart_errors.append(repr(exc))

        t1 = threading.Thread(target=cart_add_worker, args=(2,))
        t2 = threading.Thread(target=cart_add_worker, args=(3,))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert cart_errors == []
        with session_factory() as verify:
            cart_view = cart_service.get_cart(verify, user_id)
            assert cart_view.items[0].quantity == 6
            assert cart_view.subtotal == 1500.0

        # 3. Simultaneous cart mutation vs. checkout placement
        with session_factory() as s:
            preview = order_service.create_preview(s, user_id)

        race_barrier = threading.Barrier(2)
        race_outcomes: dict[str, str] = {}

        def mutate_worker() -> None:
            with session_factory() as ws:
                race_barrier.wait(timeout=5)
                try:
                    cart_service.add_item(ws, user_id, dish_id=dish_id, quantity=1)
                    outcome = "mutated"
                except CartConflictError:
                    outcome = "conflict"
                with lock:
                    race_outcomes["mutate"] = outcome

        def checkout_worker() -> None:
            with session_factory() as ws:
                race_barrier.wait(timeout=5)
                try:
                    order_service.place_order(
                        ws,
                        user_id,
                        preview_id=preview.preview_id,
                        confirmation_token=preview.confirmation_token,
                    )
                    outcome = "placed"
                except OrderConflictError:
                    outcome = "conflict"
                with lock:
                    race_outcomes["checkout"] = outcome

        t1 = threading.Thread(target=mutate_worker)
        t2 = threading.Thread(target=checkout_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        # Valid serialized outcomes: either checkout placed qty=6 OR mutation changed cart and checkout conflicted!
        if race_outcomes["checkout"] == "placed":
            with session_factory() as verify:
                orders = order_service.list_orders(verify, user_id)
                assert orders.total == 1
                assert orders.items[0].total_amount == 1500.0
                placed_order_id = orders.items[0].id
        else:
            assert race_outcomes["checkout"] == "conflict"
            assert race_outcomes["mutate"] == "mutated"
            with session_factory() as verify:
                assert order_service.list_orders(verify, user_id).total == 0
                assert cart_service.get_cart(verify, user_id).items[0].quantity == 7
                fresh = order_service.create_preview(verify, user_id)
                placed = order_service.place_order(
                    verify,
                    user_id,
                    preview_id=fresh.preview_id,
                    confirmation_token=fresh.confirmation_token,
                )
                placed_order_id = placed.id

        # 4. Simultaneous duplicate cancellation (idempotent, identical cancelled_at)
        cancel_barrier = threading.Barrier(2)
        cancel_timestamps: list[str] = []

        def cancel_worker() -> None:
            with session_factory() as ws:
                cancel_barrier.wait(timeout=5)
                resp = order_service.cancel_order(
                    ws, user_id, placed_order_id, reason="Race cancel"
                )
                with lock:
                    cancel_timestamps.append(resp.cancelled_at.isoformat())  # type: ignore[union-attr]

        t1 = threading.Thread(target=cancel_worker)
        t2 = threading.Thread(target=cancel_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert len(cancel_timestamps) == 2
        assert cancel_timestamps[0] == cancel_timestamps[1]

        # 5. Simultaneous token revocation (exactly 1 revokes, 1 rejected)
        with session_factory() as verify:
            auth_user = auth_service.authenticate_bearer_token(
                verify, issued.access_token
            )
        revoke_barrier = threading.Barrier(2)
        revoke_outcomes: list[str] = []

        def revoke_worker() -> None:
            with session_factory() as ws:
                revoke_barrier.wait(timeout=5)
                try:
                    auth_service.revoke_current_token(ws, auth_user)
                    outcome = "revoked"
                except AuthenticationError:
                    outcome = "rejected"
                with lock:
                    revoke_outcomes.append(outcome)

        t1 = threading.Thread(target=revoke_worker)
        t2 = threading.Thread(target=revoke_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert sorted(revoke_outcomes) == ["rejected", "revoked"]
    finally:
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
                    cleanup.execute(
                        delete(CartItem).where(CartItem.cart_id.in_(cart_ids))
                    )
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
