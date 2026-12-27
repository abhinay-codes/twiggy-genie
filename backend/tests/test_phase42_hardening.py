"""Tests for Phase 4.2 commerce logic hardening."""

from __future__ import annotations

from collections.abc import Generator
from datetime import time
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import get_db
from app.main import create_app
from app.models import (
    Allergen,
    Dish,
    DishAllergen,
    Restaurant,
    UserProfile,
    UserProfileAllergen,
)
from app.schemas.profile import ProfileUpdateRequest
from app.services import order_service, profile_service
from app.services.profile_service import ProfileAccessDeniedError


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_hardening_catalog(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="peanut", display_name="Peanut"),
        ]
    )
    db_session.add(
        Restaurant(
            id="RH01",
            name="Hardening Kitchen",
            city="Bengaluru",
            cuisine="North Indian",
            description="Phase 4.2 hardening test restaurant.",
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
    db_session.add(
        Dish(
            id="DH001",
            restaurant_id="RH01",
            name="Paneer Tikka",
            veg_type="veg",
            jain_friendly=False,
            spice_level=2,
            price=Decimal("250.00"),
            prep_minutes=15,
            rating=Decimal("4.5"),
            is_available=True,
        )
    )
    db_session.flush()
    db_session.add(DishAllergen(dish_id="DH001", allergen_code="dairy"))
    db_session.commit()


def _issue_user(
    client: TestClient,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    budget: float | None = 500.0,
) -> tuple[UUID, dict[str, str]]:
    payload: dict[str, object] = {
        "diet": diet,
        "allergens": allergens or [],
        "city": "Bengaluru",
        "budget": budget,
    }
    resp = client.post("/api/eval/token", json=payload)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return UUID(data["user_id"]), {"Authorization": f"Bearer {data['access_token']}"}


def test_settings_validates_delivery_fee_and_tax_rate() -> None:
    db_url = "postgresql+psycopg://u:p@127.0.0.1:5432/db"

    # Defaults preserved
    default_cfg = Settings(database_url=db_url, _env_file=None)
    assert default_cfg.delivery_fee_inr == "0.00"
    assert default_cfg.tax_rate == "0.00"

    # Valid Decimal-compatible values accepted
    valid_cfg = Settings(
        database_url=db_url,
        delivery_fee_inr="49.50",
        tax_rate="0.05",
        _env_file=None,
    )
    assert Decimal(valid_cfg.delivery_fee_inr) == Decimal("49.50")
    assert Decimal(valid_cfg.tax_rate) == Decimal("0.05")

    # Invalid & negative delivery_fee_inr rejected
    for bad in ("-1", "-0.01", "abc", "", "   ", "NaN", "Infinity", True):
        with pytest.raises(ValidationError):
            Settings(database_url=db_url, delivery_fee_inr=bad, _env_file=None)

    # Invalid & negative tax_rate rejected
    for bad in ("-0.05", "-1", "xyz", "", "   ", "NaN", "Infinity", False):
        with pytest.raises(ValidationError):
            Settings(database_url=db_url, tax_rate=bad, _env_file=None)


@pytest.mark.db
def test_budget_visibility_cart_vs_checkout_and_non_blocking(
    db_session: Session,
) -> None:
    _seed_hardening_catalog(db_session)
    client = _client_for_session(db_session)

    # 1. Unlimited (null) budget
    _u_null, h_null = _issue_user(client, budget=None)
    empty_null = client.get("/api/cart", headers=h_null).json()
    assert empty_null["exceeds_budget"] is False
    assert empty_null["budget_remaining"] is None

    cart_null = client.post(
        "/api/cart/items",
        headers=h_null,
        json={"dish_id": "DH001", "quantity": 1},
    ).json()
    assert cart_null["exceeds_budget"] is False
    assert cart_null["budget_remaining"] is None

    preview_null = client.post("/api/checkout/preview", headers=h_null).json()
    assert preview_null["exceeds_budget"] is False
    assert preview_null["budget_remaining"] is None

    # 2. Budget = 500.00: under (250), equal (500), over (750) — all NON-BLOCKING
    user_id, headers = _issue_user(client, budget=500.0)
    empty = client.get("/api/cart", headers=headers).json()
    assert empty["exceeds_budget"] is False
    assert empty["budget_remaining"] == 500.0

    # Under budget: 250 <= 500 -> remaining 250
    c1 = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "DH001", "quantity": 1},
    )
    assert c1.status_code == 200
    assert c1.json()["subtotal"] == 250.0
    assert c1.json()["exceeds_budget"] is False
    assert c1.json()["budget_remaining"] == 250.0

    item_id = c1.json()["items"][0]["id"]

    # Equal to budget: 500 == 500 -> exceeds_budget=False, remaining 0.0
    c2 = client.put(
        f"/api/cart/items/{item_id}",
        headers=headers,
        json={"quantity": 2},
    )
    assert c2.status_code == 200
    assert c2.json()["subtotal"] == 500.0
    assert c2.json()["exceeds_budget"] is False
    assert c2.json()["budget_remaining"] == 0.0

    # Cart subtotal fits budget (500), but checkout preview WITH fee+tax exceeds it!
    fee_tax_settings = Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
        delivery_fee_inr="40.00",
        tax_rate="0.05",
        _env_file=None,
    )
    # subtotal=500.00, fee=40.00, tax=25.00 -> total=565.00; remaining = -65.00
    preview_with_fees = order_service.create_preview(
        db_session, user_id, settings=fee_tax_settings
    )
    assert preview_with_fees.total_amount == 565.0
    assert preview_with_fees.exceeds_budget is True
    assert preview_with_fees.budget_remaining == -65.0

    # Over budget in cart: 750 > 500 -> exceeds_budget=True, remaining -250.0 (non-blocking)
    c3 = client.put(
        f"/api/cart/items/{item_id}",
        headers=headers,
        json={"quantity": 3},
    )
    assert c3.status_code == 200
    assert c3.json()["subtotal"] == 750.0
    assert c3.json()["exceeds_budget"] is True
    assert c3.json()["budget_remaining"] == -250.0

    # Over-budget checkout preview and order placement BOTH still succeed
    p_over = client.post("/api/checkout/preview", headers=headers)
    assert p_over.status_code == 201
    p_data = p_over.json()
    assert p_data["total_amount"] == 750.0
    assert p_data["exceeds_budget"] is True
    assert p_data["budget_remaining"] == -250.0

    placed = client.post(
        "/api/orders",
        headers=headers,
        json={
            "preview_id": p_data["preview_id"],
            "confirmation_token": p_data["confirmation_token"],
        },
    )
    assert placed.status_code == 201


@pytest.mark.db
def test_quantity_update_revalidates_increases_and_allows_decreases(
    db_session: Session,
) -> None:
    _seed_hardening_catalog(db_session)
    client = _client_for_session(db_session)
    user_id, headers = _issue_user(client, diet="veg", allergens=[], budget=2000.0)

    added = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "DH001", "quantity": 4},
    ).json()
    item_id = added["items"][0]["id"]
    dish = db_session.get(Dish, "DH001")
    rest = db_session.get(Restaurant, "RH01")
    profile = db_session.get(UserProfile, user_id)
    assert dish is not None and rest is not None and profile is not None

    # 1. Unavailable dish: increase rejected (404, no mutation), decrease allowed (200)
    dish.is_available = False
    db_session.commit()
    assert (
        client.put(
            f"/api/cart/items/{item_id}",
            headers=headers,
            json={"quantity": 5},
        ).status_code
        == 404
    )
    assert client.get("/api/cart", headers=headers).json()["items"][0]["quantity"] == 4

    dec1 = client.put(
        f"/api/cart/items/{item_id}",
        headers=headers,
        json={"quantity": 3},
    )
    assert dec1.status_code == 200
    assert dec1.json()["items"][0]["quantity"] == 3
    dish.is_available = True
    db_session.commit()

    # 2. Closed restaurant: increase rejected (409, no mutation), decrease allowed (200)
    rest.is_open = False
    db_session.commit()
    assert (
        client.put(
            f"/api/cart/items/{item_id}",
            headers=headers,
            json={"quantity": 4},
        ).status_code
        == 409
    )
    assert client.get("/api/cart", headers=headers).json()["items"][0]["quantity"] == 3

    dec2 = client.put(
        f"/api/cart/items/{item_id}",
        headers=headers,
        json={"quantity": 2},
    )
    assert dec2.status_code == 200
    assert dec2.json()["items"][0]["quantity"] == 2
    rest.is_open = True
    db_session.commit()

    # 3. Newly incompatible diet/allergen: increase rejected (400, no mutation), decrease allowed (200)
    profile.diet = "jain"
    db_session.commit()
    assert (
        client.put(
            f"/api/cart/items/{item_id}",
            headers=headers,
            json={"quantity": 3},
        ).status_code
        == 400
    )
    assert client.get("/api/cart", headers=headers).json()["items"][0]["quantity"] == 2

    profile.diet = "veg"
    db_session.add(UserProfileAllergen(user_id=user_id, allergen_code="dairy"))
    db_session.commit()
    assert (
        client.put(
            f"/api/cart/items/{item_id}",
            headers=headers,
            json={"quantity": 3},
        ).status_code
        == 400
    )
    dec3 = client.put(
        f"/api/cart/items/{item_id}",
        headers=headers,
        json={"quantity": 1},
    )
    assert dec3.status_code == 200
    assert dec3.json()["items"][0]["quantity"] == 1


@pytest.mark.db
def test_profile_service_enforces_actor_user_id_when_provided(
    db_session: Session,
) -> None:
    _seed_hardening_catalog(db_session)
    client = _client_for_session(db_session)
    user_a, _h_a = _issue_user(client, diet="veg")
    user_b, _h_b = _issue_user(client, diet="nonveg")

    # Owner succeeds
    assert profile_service.get_profile(db_session, user_a, actor_user_id=user_a).user_id == user_a

    # Mismatched actor rejected directly in service layer (no FastAPI dependency)
    with pytest.raises(ProfileAccessDeniedError):
        profile_service.get_profile(db_session, user_a, actor_user_id=user_b)

    with pytest.raises(ProfileAccessDeniedError):
        profile_service.update_profile(
            db_session,
            user_a,
            ProfileUpdateRequest(diet="veg", allergens=[], city="Mumbai", budget=300),
            actor_user_id=user_b,
        )

    # Omitting mandatory actor_user_id is rejected (Phase 4.4.2)
    with pytest.raises(TypeError):
        profile_service.get_profile(db_session, user_a)  # type: ignore[call-arg]
