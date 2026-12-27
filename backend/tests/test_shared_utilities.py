"""Focused tests for shared core utilities and repository common helpers."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

import pytest
from sqlalchemy.orm import Session

from app.core.utils import normalize_optional_text, quantize_money, to_utc
from app.models import Allergen, Dish, DishAllergen, Restaurant, User, UserProfile
from app.repositories import cart_repository
from app.repositories.common import escape_like_pattern, load_dish_allergens_map


def test_to_utc_conversions_and_none() -> None:
    assert to_utc(None) is None

    utc_dt = datetime(2026, 12, 27, 8, 30, 0, tzinfo=UTC)
    assert to_utc(utc_dt) == utc_dt
    assert to_utc(utc_dt).tzinfo == UTC

    ist = timezone(timedelta(hours=5, minutes=30))
    ist_dt = datetime(2026, 12, 27, 14, 0, 0, tzinfo=ist)
    converted = to_utc(ist_dt)
    assert converted == utc_dt
    assert converted.tzinfo == UTC

    naive_dt = datetime(2026, 12, 27, 8, 30, 0)
    naive_converted = to_utc(naive_dt)
    assert naive_converted == utc_dt
    assert naive_converted.tzinfo == UTC


def test_quantize_money_half_up_and_invalid_inputs() -> None:
    assert quantize_money(Decimal("12")) == Decimal("12.00")
    assert quantize_money(Decimal("12.345")) == Decimal("12.35")
    assert quantize_money(Decimal("12.344")) == Decimal("12.34")
    assert quantize_money(Decimal("-12.345")) == Decimal("-12.35")
    assert quantize_money(Decimal("0")) == Decimal("0.00")

    assert quantize_money(Decimal("NaN")).is_nan()
    with pytest.raises(InvalidOperation):
        quantize_money(Decimal("Infinity"))


def test_normalize_optional_text() -> None:
    assert normalize_optional_text(None) is None
    assert normalize_optional_text("") is None
    assert normalize_optional_text("   \t\n  ") is None
    assert normalize_optional_text("  Bengaluru  ") == "Bengaluru"
    assert normalize_optional_text("Plain") == "Plain"


def test_escape_like_pattern() -> None:
    assert escape_like_pattern("100%") == "%100\\%%"
    assert escape_like_pattern("a_b") == "%a\\_b%"
    assert escape_like_pattern("a\\b") == "%a\\\\b%"
    assert escape_like_pattern("spice") == "%spice%"
    assert escape_like_pattern("50%_\\x") == "%50\\%\\_\\\\x%"


@pytest.mark.db
def test_repository_common_allergen_map_and_deduplicated_cart_view(
    db_session: Session,
) -> None:
    # Empty dish list performs zero mismatch
    assert load_dish_allergens_map(db_session, []) == {}

    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="gluten", display_name="Gluten"),
            Allergen(code="peanut", display_name="Peanut"),
        ]
    )
    db_session.add(
        Restaurant(
            id="RU01",
            name="Util Kitchen",
            city="Bengaluru",
            cuisine="Indian",
            description="Utility test restaurant.",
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
    db_session.add_all(
        [
            Dish(
                id="DU001",
                restaurant_id="RU01",
                name="First Dish",
                veg_type="veg",
                jain_friendly=False,
                spice_level=1,
                price=Decimal("100.00"),
                prep_minutes=10,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DU002",
                restaurant_id="RU01",
                name="Second Dish",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("200.00"),
                prep_minutes=15,
                rating=Decimal("4.2"),
                is_available=True,
            ),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            DishAllergen(dish_id="DU001", allergen_code="peanut"),
            DishAllergen(dish_id="DU001", allergen_code="dairy"),
            DishAllergen(dish_id="DU002", allergen_code="gluten"),
        ]
    )
    user = User(role="eval_user", is_eval_user=True, is_active=True)
    db_session.add(user)
    db_session.flush()
    db_session.add(UserProfile(user_id=user.id, diet="veg", city="Bengaluru"))
    db_session.commit()

    # Batched sorted allergen map
    amap = load_dish_allergens_map(db_session, ["DU001", "DU002", "DU_NONE"])
    assert amap == {"DU001": ["dairy", "peanut"], "DU002": ["gluten"]}

    # No active cart
    assert cart_repository.get_active_cart_view(db_session, user.id) is None

    # Empty active cart
    cart = cart_repository.create_active_cart(db_session, user.id, restaurant_id=None)
    db_session.commit()
    empty_view = cart_repository.get_active_cart_view(db_session, user.id)
    assert empty_view is not None
    c_loaded, r_loaded, items_loaded = empty_view
    assert c_loaded.id == cart.id
    assert r_loaded is None
    assert items_loaded == []

    # Assign restaurant & add multiple items; check ordering and locking
    locked = cart_repository.get_active_cart_by_user(db_session, user.id, for_update=True)
    assert locked is not None
    locked.restaurant_id = "RU01"
    db_session.flush()
    item1 = cart_repository.add_cart_item(
        db_session, cart_id=locked.id, restaurant_id="RU01", dish_id="DU001", quantity=1
    )
    item2 = cart_repository.add_cart_item(
        db_session, cart_id=locked.id, restaurant_id="RU01", dish_id="DU002", quantity=2
    )
    item2.created_at = item1.created_at + timedelta(seconds=1)
    item2.updated_at = item2.created_at
    db_session.commit()

    view = cart_repository.get_active_cart_view(db_session, user.id)
    assert view is not None
    _c, rest, items = view
    assert rest is not None and rest.id == "RU01"
    assert [d.id for _i, d, _a in items] == ["DU001", "DU002"]
    assert items[0][2] == ["dairy", "peanut"]
    assert items[1][2] == ["gluten"]

    rest2, items2 = cart_repository.get_cart_items_with_dishes(db_session, cart.id)
    assert rest2 is not None and rest2.id == "RU01"
    assert [d.id for _i, d, _a in items2] == ["DU001", "DU002"]
