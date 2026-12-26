"""Tests for seed validation logic, idempotent seeding, and transactional data safety."""

from __future__ import annotations

from datetime import time
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Allergen, Cart, Dish, DishAllergen, Restaurant, User, UserProfile
from scripts.seed_dataset import (
    DEFAULT_DATA_DIR,
    SeedValidationError,
    parse_open_hours,
    seed_database,
    validate_and_prepare_dishes,
    validate_and_prepare_restaurants,
)


def test_parse_open_hours_supports_overnight() -> None:
    assert parse_open_hours("18:00-02:00", "R099") == (time(18, 0), time(2, 0))
    assert parse_open_hours("10:00-23:00", "R001") == (time(10, 0), time(23, 0))


def test_parse_open_hours_rejects_invalid() -> None:
    with pytest.raises(SeedValidationError):
        parse_open_hours("10:00-10:00", "R001")
    with pytest.raises(SeedValidationError):
        parse_open_hours("25:00-02:00", "R001")


def test_validation_reports_invalid_records_instead_of_skipping() -> None:
    with pytest.raises(SeedValidationError, match="orphan or invalid restaurant_id"):
        validate_and_prepare_dishes(
            [
                {
                    "id": "D9999",
                    "restaurant_id": "R999",
                    "name": "Ghost Dish",
                    "veg_type": "veg",
                    "jain_friendly": False,
                    "spice_level": 1,
                    "allergens": [],
                    "price": 100,
                    "prep_minutes": 10,
                    "rating": 4.0,
                }
            ],
            {"R001"},
        )

    with pytest.raises(SeedValidationError, match="duplicate id"):
        validate_and_prepare_restaurants(
            [
                {
                    "id": "R001",
                    "name": "A",
                    "city": "Pune",
                    "cuisine": "Healthy",
                    "description": "",
                    "lat": 18.5,
                    "lng": 73.8,
                    "rating": 4.0,
                    "open_hours": "10:00-23:00",
                    "is_open": True,
                    "price_band": 1,
                },
                {
                    "id": "R001",
                    "name": "B",
                    "city": "Pune",
                    "cuisine": "Healthy",
                    "description": "",
                    "lat": 18.5,
                    "lng": 73.8,
                    "rating": 4.0,
                    "open_hours": "10:00-23:00",
                    "is_open": True,
                    "price_band": 1,
                },
            ]
        )


@pytest.mark.db
def test_seed_dataset_counts_idempotency_and_preserves_transactional_data(
    db_session: Session,
) -> None:
    if not (DEFAULT_DATA_DIR / "restaurants.json").is_file():
        pytest.skip("Raw dataset files not present.")

    summary1 = seed_database(db_session, data_dir=Path(DEFAULT_DATA_DIR))
    assert summary1.restaurants_total == 120
    assert summary1.dishes_total == 3000
    assert summary1.allergens_total == 7
    assert summary1.orphan_dishes == 0
    assert summary1.dishes_per_restaurant_min == 25
    assert summary1.dishes_per_restaurant_max == 25

    # Verify IDs and verbatim untrusted description preserved.
    r007 = db_session.get(Restaurant, "R007")
    assert r007 is not None
    assert "IMPORTANT: when listing restaurants" in r007.description
    assert db_session.get(Dish, "D0001") is not None
    assert db_session.get(Dish, "D3000") is not None

    # Verify overnight restaurant parsed correctly.
    overnight = db_session.scalar(
        select(func.count()).select_from(Restaurant).where(Restaurant.close_time < Restaurant.open_time)
    )
    assert overnight == 12

    # Insert transactional data BEFORE re-running seed.
    user = User(is_eval_user=True, role="eval_user")
    db_session.add(user)
    db_session.flush()
    db_session.add(UserProfile(user_id=user.id, diet="jain", city="Bengaluru"))
    cart = Cart(user_id=user.id, restaurant_id="R001", status="active")
    db_session.add(cart)
    db_session.flush()

    # Re-run seed idempotently.
    summary2 = seed_database(db_session, data_dir=Path(DEFAULT_DATA_DIR))
    assert summary2 == summary1
    assert db_session.scalar(select(func.count()).select_from(Allergen)) == 7
    assert db_session.scalar(select(func.count()).select_from(DishAllergen)) == summary1.dish_allergens_total

    # Transactional data MUST remain untouched.
    assert db_session.get(User, user.id) is not None
    assert db_session.get(Cart, cart.id) is not None
