"""Tests for Phase 4.4.1 centralized structured DomainError exceptions."""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import DomainError
from app.main import create_app
from app.models import Allergen, AuthToken, Dish, DishAllergen, Restaurant
from app.services import (
    auth_service,
    cart_service,
    dish_service,
    order_service,
    profile_service,
    restaurant_service,
)
from app.services.auth_service import AuthenticationError
from app.services.cart_service import (
    CartConflictError,
    CartItemNotFoundError,
    DietaryRestrictionError,
)
from app.services.dish_service import DishNotFoundError
from app.services.order_service import (
    HighValueConfirmationRequiredError,
    InvalidOrderTransitionError,
    OrderConflictError,
    OrderNotFoundError,
    PreviewNotFoundError,
)
from app.services.profile_service import (
    ProfileAccessDeniedError,
    ProfileConflictError,
    ProfileNotFoundError,
    UnknownAllergenError,
)
from app.services.restaurant_service import RestaurantNotFoundError


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_exception_catalog(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="peanut", display_name="Peanut"),
        ]
    )
    db_session.add_all(
        [
            Restaurant(
                id="RE01",
                name="Open Spot",
                city="Bengaluru",
                cuisine="Indian",
                description="Open test restaurant.",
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
                id="RE02",
                name="Other Open",
                city="Bengaluru",
                cuisine="Chinese",
                description="Second open test restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.2"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=True,
            ),
            Restaurant(
                id="RE03",
                name="Closed Spot",
                city="Bengaluru",
                cuisine="Indian",
                description="Closed test restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.0"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=False,
                price_band=2,
                is_active=True,
            ),
            Restaurant(
                id="RE04",
                name="Inactive Spot",
                city="Bengaluru",
                cuisine="Indian",
                description="Inactive test restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.0"),
                open_time=time(10, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=False,
            ),
        ]
    )
    db_session.add_all(
        [
            Dish(
                id="DE001",
                restaurant_id="RE01",
                name="Paneer Bowl",
                veg_type="veg",
                jain_friendly=False,
                spice_level=1,
                price=Decimal("250.00"),
                prep_minutes=15,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DE002",
                restaurant_id="RE01",
                name="Chicken Bowl",
                veg_type="nonveg",
                jain_friendly=False,
                spice_level=2,
                price=Decimal("300.00"),
                prep_minutes=15,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DE003",
                restaurant_id="RE02",
                name="Veg Noodles",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("200.00"),
                prep_minutes=15,
                rating=Decimal("4.3"),
                is_available=True,
            ),
            Dish(
                id="DE004",
                restaurant_id="RE03",
                name="Closed Dish",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("150.00"),
                prep_minutes=15,
                rating=Decimal("4.1"),
                is_available=True,
            ),
            Dish(
                id="DE005",
                restaurant_id="RE04",
                name="Inactive Dish",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("150.00"),
                prep_minutes=15,
                rating=Decimal("4.1"),
                is_available=True,
            ),
            Dish(
                id="DE006",
                restaurant_id="RE01",
                name="Big Feast",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("2100.00"),
                prep_minutes=20,
                rating=Decimal("4.8"),
                is_available=True,
            ),
        ]
    )
    db_session.flush()
    db_session.add(DishAllergen(dish_id="DE001", allergen_code="dairy"))
    db_session.commit()


def test_domain_error_construction_defaults_validation_and_json() -> None:
    err = DomainError("Base failure")
    assert err.message == "Base failure"
    assert str(err) == "Base failure"
    assert err.code == "DOMAIN_ERROR"
    assert err.details == {}

    custom = DomainError(
        "Restaurant is closed",
        code="RESTAURANT_CLOSED",
        details={"restaurant_id": "R001"},
    )
    assert custom.to_dict() == {
        "code": "RESTAURANT_CLOSED",
        "message": "Restaurant is closed",
        "details": {"restaurant_id": "R001"},
    }
    assert json.loads(json.dumps(custom.to_dict()))["code"] == "RESTAURANT_CLOSED"

    for bad_code in ("", "lowercase", "BAD-CODE", "123_BAD", "HAS SPACE"):
        with pytest.raises(ValueError):
            DomainError("msg", code=bad_code)


def test_all_15_service_exceptions_inherit_domain_error_and_stdlib_base() -> None:
    matrix = [
        (AuthenticationError, PermissionError, "AUTHENTICATION_FAILED"),
        (ProfileNotFoundError, LookupError, "PROFILE_NOT_FOUND"),
        (ProfileAccessDeniedError, PermissionError, "PROFILE_ACCESS_DENIED"),
        (ProfileConflictError, ValueError, "PROFILE_CONFLICT"),
        (UnknownAllergenError, ValueError, "UNKNOWN_ALLERGEN"),
        (RestaurantNotFoundError, LookupError, "RESTAURANT_NOT_FOUND"),
        (DishNotFoundError, LookupError, "DISH_NOT_FOUND"),
        (CartItemNotFoundError, LookupError, "CART_ITEM_NOT_FOUND"),
        (CartConflictError, ValueError, "CART_CONFLICT"),
        (DietaryRestrictionError, ValueError, "DIET_VIOLATION"),
        (PreviewNotFoundError, LookupError, "PREVIEW_NOT_FOUND"),
        (OrderNotFoundError, LookupError, "ORDER_NOT_FOUND"),
        (OrderConflictError, ValueError, "ORDER_CONFLICT"),
        (InvalidOrderTransitionError, OrderConflictError, "INVALID_ORDER_TRANSITION"),
        (
            HighValueConfirmationRequiredError,
            OrderConflictError,
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
        ),
    ]
    for cls, std_base, expected_code in matrix:
        assert issubclass(cls, DomainError)
        assert issubclass(cls, std_base)
        inst = cls(["foo"]) if cls is UnknownAllergenError else cls("msg")
        assert inst.code == expected_code
        assert isinstance(json.dumps(inst.to_dict()), str)


@pytest.mark.db
def test_service_error_codes_distinguish_conditions_and_rest_status_preserved(
    db_session: Session,
) -> None:
    _seed_exception_catalog(db_session)
    client = _client_for_session(db_session)

    # Catalog codes
    with pytest.raises(RestaurantNotFoundError) as exc_info:
        restaurant_service.get_restaurant_detail(db_session, "MISSING")
    assert exc_info.value.code == "RESTAURANT_NOT_FOUND"
    assert json.dumps(exc_info.value.to_dict())

    with pytest.raises(DishNotFoundError) as exc_info:
        dish_service.get_dish_detail(db_session, "MISSING")
    assert exc_info.value.code == "DISH_NOT_FOUND"

    # Auth codes (expired vs revoked vs invalid) — REST remains generic 401
    tok_resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 5000},
    ).json()
    user_id = UUID(tok_resp["user_id"])
    raw_token = tok_resp["access_token"]
    headers = {"Authorization": f"Bearer {raw_token}"}

    with pytest.raises(AuthenticationError) as exc_info:
        auth_service.authenticate_bearer_token(db_session, "not-a-real-token")
    assert exc_info.value.code == "AUTHENTICATION_FAILED"

    auth_token_row = db_session.query(AuthToken).filter_by(user_id=user_id).one()
    with pytest.raises(AuthenticationError) as exc_info:
        auth_service.authenticate_bearer_token(
            db_session,
            raw_token,
            now=auth_token_row.expires_at + timedelta(seconds=1),
        )
    assert exc_info.value.code == "TOKEN_EXPIRED"

    # Cart codes: inactive, closed, cross-restaurant, version conflict, qty limit, diet, allergen
    with pytest.raises(DishNotFoundError) as exc_info:
        cart_service.add_item(db_session, user_id, dish_id="DE005", quantity=1)
    assert exc_info.value.code == "RESTAURANT_INACTIVE"

    with pytest.raises(CartConflictError) as exc_info:
        cart_service.add_item(db_session, user_id, dish_id="DE004", quantity=1)
    assert exc_info.value.code == "RESTAURANT_CLOSED"
    assert client.post(
        "/api/cart/items", headers=headers, json={"dish_id": "DE004", "quantity": 1}
    ).status_code == 409

    with pytest.raises(DietaryRestrictionError) as exc_info:
        cart_service.add_item(db_session, user_id, dish_id="DE002", quantity=1)
    assert exc_info.value.code == "DIET_VIOLATION"

    # Allergen violation code
    u_alg_resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["dairy"], "city": "Bengaluru"},
    ).json()
    with pytest.raises(DietaryRestrictionError) as exc_info:
        cart_service.add_item(
            db_session, UUID(u_alg_resp["user_id"]), dish_id="DE001", quantity=1
        )
    assert exc_info.value.code == "ALLERGEN_VIOLATION"
    assert exc_info.value.details["conflicting_allergens"] == ["dairy"]

    # Empty cart preview code
    with pytest.raises(OrderConflictError) as exc_info:
        order_service.create_preview(db_session, user_id)
    assert exc_info.value.code == "EMPTY_CART"

    # Valid add -> version conflict -> cross-restaurant -> quantity overflow
    cart_service.add_item(db_session, user_id, dish_id="DE001", quantity=60)
    with pytest.raises(CartConflictError) as exc_info:
        cart_service.add_item(
            db_session, user_id, dish_id="DE001", quantity=1, expected_version=99
        )
    assert exc_info.value.code == "CART_VERSION_CONFLICT"

    with pytest.raises(CartConflictError) as exc_info:
        cart_service.add_item(db_session, user_id, dish_id="DE003", quantity=1)
    assert exc_info.value.code == "CROSS_RESTAURANT_CART"

    with pytest.raises(CartConflictError) as exc_info:
        cart_service.add_item(db_session, user_id, dish_id="DE001", quantity=50)
    assert exc_info.value.code == "QUANTITY_LIMIT_EXCEEDED"

    # Order codes: expired preview, price drift, high-value, already used
    cart_service.clear_cart(db_session, user_id)
    cart_service.add_item(db_session, user_id, dish_id="DE006", quantity=1)
    t0 = datetime.now(UTC)
    prev = order_service.create_preview(db_session, user_id, now=t0)

    with pytest.raises(OrderConflictError) as exc_info:
        order_service.place_order(
            db_session,
            user_id,
            preview_id=prev.preview_id,
            confirmation_token=prev.confirmation_token,
            now=t0 + timedelta(minutes=11),
        )
    assert exc_info.value.code == "PREVIEW_EXPIRED"

    with pytest.raises(HighValueConfirmationRequiredError) as exc_info:
        order_service.place_order(
            db_session,
            user_id,
            preview_id=prev.preview_id,
            confirmation_token=prev.confirmation_token,
            now=t0 + timedelta(seconds=1),
        )
    assert exc_info.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"

    # Price drift
    big_dish = db_session.get(Dish, "DE006")
    assert big_dish is not None
    big_dish.price = Decimal("2200.00")
    db_session.commit()
    with pytest.raises(OrderConflictError) as exc_info:
        order_service.place_order(
            db_session,
            user_id,
            preview_id=prev.preview_id,
            confirmation_token=prev.confirmation_token,
            high_value_confirmation_token=prev.high_value_confirmation_token,
            now=t0 + timedelta(seconds=2),
        )
    assert exc_info.value.code == "PRICE_DRIFT"
    assert exc_info.value.details["preview_total"] == "2100.00"
    assert exc_info.value.details["current_total"] == "2200.00"

    # Unavailable dish at checkout
    big_dish.price = Decimal("2100.00")
    big_dish.is_available = False
    db_session.commit()
    with pytest.raises(OrderConflictError) as exc_info:
        order_service.create_preview(db_session, user_id)
    assert exc_info.value.code == "ORDER_DISH_UNAVAILABLE"

    # Closed restaurant at checkout
    big_dish.is_available = True
    rest = db_session.get(Restaurant, "RE01")
    assert rest is not None
    rest.is_open = False
    db_session.commit()
    with pytest.raises(OrderConflictError) as exc_info:
        order_service.create_preview(db_session, user_id)
    assert exc_info.value.code == "ORDER_RESTAURANT_UNAVAILABLE"

    # Revoke token -> TOKEN_REVOKED internally, generic 401 over HTTP
    rest.is_open = True
    db_session.commit()
    assert client.post("/api/auth/revoke", headers=headers).status_code == 200
    with pytest.raises(AuthenticationError) as exc_info:
        auth_service.authenticate_bearer_token(db_session, raw_token)
    assert exc_info.value.code == "TOKEN_REVOKED"
    assert client.get(f"/api/profiles/{user_id}", headers=headers).status_code == 401

    # Profile access denied code
    with pytest.raises(ProfileAccessDeniedError) as exc_info:
        profile_service.get_profile(db_session, user_id, actor_user_id=uuid4())
    assert exc_info.value.code == "PROFILE_ACCESS_DENIED"
