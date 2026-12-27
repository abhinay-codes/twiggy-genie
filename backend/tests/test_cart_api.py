"""Tests for Phase 3.5 authenticated Cart APIs (Option A live `dishes.price` joins)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import time
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.main import create_app
from app.models import Allergen, Cart, CartItem, Dish, DishAllergen, Restaurant
from app.repositories import cart_repository
from app.services import cart_service
from app.services.cart_service import CartConflictError, DietaryRestrictionError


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
            Allergen(code="egg", display_name="Egg"),
            Allergen(code="peanut", display_name="Peanut"),
            Allergen(code="shellfish", display_name="Shellfish"),
        ]
    )
    db_session.add_all(
        [
            Restaurant(
                id="RC01",
                name="Spice Open",
                city="Bengaluru",
                cuisine="South Indian",
                description="Open restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.5"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=True,
            ),
            Restaurant(
                id="RC02",
                name="Second Kitchen",
                city="Bengaluru",
                cuisine="North Indian",
                description="Another open restaurant.",
                lat=Decimal("12.935200"),
                lng=Decimal("77.624500"),
                rating=Decimal("4.2"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=True,
            ),
            Restaurant(
                id="RC03",
                name="Closed Diner",
                city="Bengaluru",
                cuisine="Chinese",
                description="Closed restaurant.",
                lat=Decimal("12.950000"),
                lng=Decimal("77.600000"),
                rating=Decimal("4.0"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=False,
                price_band=2,
                is_active=True,
            ),
            Restaurant(
                id="RC04",
                name="Retired Spot",
                city="Bengaluru",
                cuisine="Healthy",
                description="Inactive restaurant.",
                lat=Decimal("12.960000"),
                lng=Decimal("77.610000"),
                rating=Decimal("4.7"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=1,
                is_active=False,
            ),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            Dish(
                id="DC001",
                restaurant_id="RC01",
                name="Jain Idli",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("199.90"),
                prep_minutes=10,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DC002",
                restaurant_id="RC01",
                name="Veg Masala Dosa",
                veg_type="veg",
                jain_friendly=False,
                spice_level=3,
                price=Decimal("100.10"),
                prep_minutes=15,
                rating=Decimal("4.3"),
                is_available=True,
            ),
            Dish(
                id="DC003",
                restaurant_id="RC01",
                name="Jain Peanut Laddu",
                veg_type="veg",
                jain_friendly=True,
                spice_level=0,
                price=Decimal("120.00"),
                prep_minutes=5,
                rating=Decimal("4.4"),
                is_available=True,
            ),
            Dish(
                id="DC004",
                restaurant_id="RC01",
                name="Egg Roll",
                veg_type="egg",
                jain_friendly=False,
                spice_level=2,
                price=Decimal("150.00"),
                prep_minutes=12,
                rating=Decimal("4.1"),
                is_available=True,
            ),
            Dish(
                id="DC005",
                restaurant_id="RC01",
                name="Prawn Curry",
                veg_type="nonveg",
                jain_friendly=False,
                spice_level=4,
                price=Decimal("320.00"),
                prep_minutes=20,
                rating=Decimal("4.6"),
                is_available=True,
            ),
            Dish(
                id="DC006",
                restaurant_id="RC01",
                name="Sold Out Soup",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("90.00"),
                prep_minutes=10,
                rating=Decimal("4.0"),
                is_available=False,
            ),
            Dish(
                id="DC007",
                restaurant_id="RC02",
                name="Paneer Tikka",
                veg_type="veg",
                jain_friendly=True,
                spice_level=2,
                price=Decimal("260.00"),
                prep_minutes=18,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DC008",
                restaurant_id="RC03",
                name="Closed Noodles",
                veg_type="veg",
                jain_friendly=True,
                spice_level=2,
                price=Decimal("180.00"),
                prep_minutes=15,
                rating=Decimal("4.0"),
                is_available=True,
            ),
            Dish(
                id="DC009",
                restaurant_id="RC04",
                name="Inactive Salad",
                veg_type="veg",
                jain_friendly=True,
                spice_level=0,
                price=Decimal("140.00"),
                prep_minutes=10,
                rating=Decimal("4.8"),
                is_available=True,
            ),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            DishAllergen(dish_id="DC003", allergen_code="peanut"),
            DishAllergen(dish_id="DC004", allergen_code="egg"),
            DishAllergen(dish_id="DC005", allergen_code="shellfish"),
        ]
    )
    db_session.commit()


def _issue_headers(
    client: TestClient, *, diet: str = "nonveg", allergens: list[str] | None = None
) -> tuple[dict[str, str], UUID]:
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": "Bengaluru",
            "budget": 1000,
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, UUID(data["user_id"])


@pytest.mark.db
def test_cart_auth_and_ownership_isolation(db_session: Session) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)

    # Unauthenticated calls return 401.
    assert client.get("/api/cart").status_code == 401
    assert client.post("/api/cart/items", json={"dish_id": "DC001", "quantity": 1}).status_code == 401
    assert client.delete("/api/cart").status_code == 401
    assert client.get("/api/cart", headers={"Authorization": "Bearer invalid"}).status_code == 401

    hdr_a, _uid_a = _issue_headers(client, diet="nonveg")
    hdr_b, _uid_b = _issue_headers(client, diet="nonveg")

    add_a = client.post("/api/cart/items", headers=hdr_a, json={"dish_id": "DC001", "quantity": 1})
    assert add_a.status_code == 200
    item_id_a = add_a.json()["items"][0]["id"]

    # User B sees empty cart and cannot mutate User A's item.
    assert client.get("/api/cart", headers=hdr_b).json()["items"] == []
    assert (
        client.put(f"/api/cart/items/{item_id_a}", headers=hdr_b, json={"quantity": 5}).status_code
        == 404
    )
    assert client.delete(f"/api/cart/items/{item_id_a}", headers=hdr_b).status_code == 404


@pytest.mark.db
def test_cart_full_lifecycle_and_empty_cart_invariant(db_session: Session) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)
    hdr, uid = _issue_headers(client, diet="nonveg")

    # Empty cart GET does NOT create a database row.
    empty = client.get("/api/cart", headers=hdr)
    assert empty.status_code == 200
    assert empty.json()["id"] is None
    assert empty.json()["version"] == 0
    assert empty.json()["subtotal"] == 0.0
    assert db_session.scalar(select(func.count()).select_from(Cart).where(Cart.user_id == uid)) == 0

    # Add first item (sets restaurant_id=RC01, version=1).
    r1 = client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC001", "quantity": 2})
    assert r1.status_code == 200
    c1 = r1.json()
    assert c1["restaurant_id"] == "RC01"
    assert c1["restaurant_name"] == "Spice Open"
    assert c1["version"] == 1
    assert c1["subtotal"] == 399.8  # 199.90 * 2
    idli_item_id = c1["items"][0]["id"]

    # Add second item from same restaurant (version=2).
    r2 = client.post(
        "/api/cart/items",
        headers=hdr,
        json={"dish_id": "DC002", "quantity": 1, "expected_version": 1},
    )
    assert r2.status_code == 200
    c2 = r2.json()
    assert c2["version"] == 2
    assert c2["subtotal"] == 499.9  # 399.80 + 100.10
    dosa_item_id = next(i["id"] for i in c2["items"] if i["dish_id"] == "DC002")

    # Duplicate add increments quantity deterministically (2 + 1 = 3).
    r3 = client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC001", "quantity": 1})
    assert r3.status_code == 200
    c3 = r3.json()
    assert c3["version"] == 3
    idli_after = next(i for i in c3["items"] if i["dish_id"] == "DC001")
    assert idli_after["quantity"] == 3
    assert idli_after["line_total"] == 599.7  # 199.90 * 3
    assert c3["subtotal"] == 699.8  # 599.70 + 100.10

    # Stale expected_version returns 409.
    stale = client.put(
        f"/api/cart/items/{idli_item_id}",
        headers=hdr,
        json={"quantity": 1, "expected_version": 1},
    )
    assert stale.status_code == 409

    # Update quantity.
    upd = client.put(
        f"/api/cart/items/{idli_item_id}",
        headers=hdr,
        json={"quantity": 1, "expected_version": 3},
    )
    assert upd.status_code == 200
    assert upd.json()["version"] == 4
    assert upd.json()["subtotal"] == 300.0  # 199.90 + 100.10

    # Remove first item -> restaurant stays RC01.
    rm1 = client.delete(f"/api/cart/items/{idli_item_id}", headers=hdr)
    assert rm1.status_code == 200
    assert rm1.json()["restaurant_id"] == "RC01"
    assert len(rm1.json()["items"]) == 1

    # Remove last item -> cart stays active with restaurant_id=NULL.
    rm2 = client.delete(f"/api/cart/items/{dosa_item_id}", headers=hdr)
    assert rm2.status_code == 200
    empty_again = rm2.json()
    assert empty_again["status"] == "active"
    assert empty_again["restaurant_id"] is None
    assert empty_again["items"] == []
    assert empty_again["subtotal"] == 0.0

    # Adding from another restaurant (RC02) now succeeds because cart is empty.
    switch = client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC007", "quantity": 1})
    assert switch.status_code == 200
    assert switch.json()["restaurant_id"] == "RC02"

    # Clear cart resets restaurant_id to NULL while keeping cart active.
    cleared = client.delete("/api/cart", headers=hdr)
    assert cleared.status_code == 200
    assert cleared.json()["status"] == "active"
    assert cleared.json()["restaurant_id"] is None
    assert cleared.json()["items"] == []


@pytest.mark.db
def test_cart_business_rules_restaurant_and_dish_guards(db_session: Session) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)
    hdr, _uid = _issue_headers(client, diet="nonveg")

    # Add item from RC01.
    assert (
        client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC001", "quantity": 1}).status_code
        == 200
    )

    # Cross-restaurant item rejected with 409; existing cart unchanged.
    cross = client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC007", "quantity": 1})
    assert cross.status_code == 409
    assert client.get("/api/cart", headers=hdr).json()["restaurant_id"] == "RC01"

    # Closed restaurant rejected with 409.
    assert (
        client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC008", "quantity": 1}).status_code
        == 409
    )
    # Inactive restaurant, unavailable dish, and unknown dish return 404.
    assert (
        client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC009", "quantity": 1}).status_code
        == 404
    )
    assert (
        client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC006", "quantity": 1}).status_code
        == 404
    )
    assert (
        client.post("/api/cart/items", headers=hdr, json={"dish_id": "NOPE", "quantity": 1}).status_code
        == 404
    )

    # Invalid quantities & client-supplied prices rejected with 422.
    for bad in (
        {"dish_id": "DC001", "quantity": 0},
        {"dish_id": "DC001", "quantity": -1},
        {"dish_id": "DC001", "quantity": 101},
        {"dish_id": "DC001", "quantity": 1, "price": 1.0},
        {"dish_id": "DC001", "quantity": 1, "unit_price": 1.0},
        {"dish_id": "DC001", "quantity": 1, "user_id": str(uuid4())},
    ):
        assert client.post("/api/cart/items", headers=hdr, json=bad).status_code == 422

    # Quantity overflow past 100 on duplicate add returns 409.
    overflow = client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC001", "quantity": 100})
    assert overflow.status_code == 409


@pytest.mark.db
def test_dietary_and_allergen_enforcement_across_all_diets(db_session: Session) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)

    veg_hdr, _ = _issue_headers(client, diet="veg")
    assert client.post("/api/cart/items", headers=veg_hdr, json={"dish_id": "DC002", "quantity": 1}).status_code == 200
    assert client.post("/api/cart/items", headers=veg_hdr, json={"dish_id": "DC004", "quantity": 1}).status_code == 400
    assert client.post("/api/cart/items", headers=veg_hdr, json={"dish_id": "DC005", "quantity": 1}).status_code == 400

    jain_hdr, _ = _issue_headers(client, diet="jain", allergens=["peanut"])
    assert client.post("/api/cart/items", headers=jain_hdr, json={"dish_id": "DC001", "quantity": 1}).status_code == 200
    assert client.post("/api/cart/items", headers=jain_hdr, json={"dish_id": "DC002", "quantity": 1}).status_code == 400
    # Jain-friendly dish containing peanut MUST still be rejected.
    peanut_rej = client.post("/api/cart/items", headers=jain_hdr, json={"dish_id": "DC003", "quantity": 1})
    assert peanut_rej.status_code == 400
    assert "peanut" in peanut_rej.json()["detail"].lower()

    egg_hdr, _ = _issue_headers(client, diet="eggetarian")
    assert client.post("/api/cart/items", headers=egg_hdr, json={"dish_id": "DC004", "quantity": 1}).status_code == 200
    assert client.post("/api/cart/items", headers=egg_hdr, json={"dish_id": "DC005", "quantity": 1}).status_code == 400

    nonveg_hdr, _ = _issue_headers(client, diet="nonveg", allergens=["shellfish"])
    assert client.post("/api/cart/items", headers=nonveg_hdr, json={"dish_id": "DC004", "quantity": 1}).status_code == 200
    shell_rej = client.post("/api/cart/items", headers=nonveg_hdr, json={"dish_id": "DC005", "quantity": 1})
    assert shell_rej.status_code == 400
    assert "shellfish" in shell_rej.json()["detail"].lower()


@pytest.mark.db
def test_live_decimal_pricing_and_transaction_rollback(db_session: Session) -> None:
    _seed_catalog(db_session)
    client = _client_for_session(db_session)
    hdr, uid = _issue_headers(client, diet="nonveg")

    # Verify exact Decimal arithmetic directly.
    d_a = Dish(id="TMP1", restaurant_id="RC01", name="A", veg_type="veg", jain_friendly=True, spice_level=0, price=Decimal("0.10"), prep_minutes=5, rating=Decimal("4.0"))
    d_b = Dish(id="TMP2", restaurant_id="RC01", name="B", veg_type="veg", jain_friendly=True, spice_level=0, price=Decimal("0.20"), prep_minutes=5, rating=Decimal("4.0"))
    i_a = CartItem(cart_id=uuid4(), restaurant_id="RC01", dish_id="TMP1", quantity=1)
    i_b = CartItem(cart_id=uuid4(), restaurant_id="RC01", dish_id="TMP2", quantity=1)
    _, subtotal = cart_service.compute_cart_totals([(i_a, d_a, []), (i_b, d_b, [])])
    assert subtotal == Decimal("0.30")

    # Rollback on simulated DB failure leaves no partial cart or item rows.
    with patch.object(
        cart_repository, "add_cart_item", side_effect=RuntimeError("Simulated insert error")
    ):
        with pytest.raises(RuntimeError, match="Simulated insert error"):
            cart_service.add_item(db_session, uid, dish_id="DC001", quantity=1)

    assert db_session.scalar(select(func.count()).select_from(Cart).where(Cart.user_id == uid)) == 0
    assert db_session.scalar(select(func.count()).select_from(CartItem)) == 0

    # Normal add reflects live dishes.price (Option A).
    added = client.post("/api/cart/items", headers=hdr, json={"dish_id": "DC001", "quantity": 2})
    assert added.status_code == 200
    assert added.json()["items"][0]["unit_price"] == 199.9

    # Updating catalog dishes.price is immediately reflected on GET /api/cart (Option A live join).
    dish = db_session.get(Dish, "DC001")
    assert dish is not None
    dish.price = Decimal("210.50")
    db_session.commit()
    refreshed = client.get("/api/cart", headers=hdr)
    assert refreshed.status_code == 200
    assert refreshed.json()["items"][0]["unit_price"] == 210.5
    assert refreshed.json()["subtotal"] == 421.0

    # Domain exceptions raised cleanly without FastAPI coupling.
    with pytest.raises(CartConflictError):
        cart_service.add_item(db_session, uid, dish_id="DC008", quantity=1)
    with pytest.raises(DietaryRestrictionError):
        cart_service._validate_diet_and_allergens(
            diet="veg", user_allergens=set(), dish=Dish(veg_type="nonveg", jain_friendly=False), dish_allergens=[]
        )
