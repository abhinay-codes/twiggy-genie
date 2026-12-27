"""Direct service-layer contract, regression, and concurrent cart creation tests.

Zero FastAPI TestClient usage — verifies every commerce service directly against PostgreSQL.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import create_session_factory
from app.core.exceptions import DomainError
from app.models import (
    Allergen,
    AuthToken,
    Cart,
    CartItem,
    Dish,
    DishAllergen,
    Restaurant,
    User,
    UserProfile,
    UserProfileAllergen,
)
from app.schemas.auth import AuthenticatedUser, EvalTokenRequest
from app.schemas.profile import ProfileCreateRequest, ProfileUpdateRequest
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
    SimulatorAccessDeniedError,
    SimulatorDisabledError,
)
from app.services.profile_service import (
    ProfileAccessDeniedError,
    UnknownAllergenError,
)
from app.services.restaurant_service import RestaurantNotFoundError


def _seed_contract_catalog(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="peanut", display_name="Peanut"),
        ]
    )
    db_session.add_all(
        [
            Restaurant(
                id="SC01",
                name="Contract Bistro",
                city="Bengaluru",
                cuisine="South Indian",
                description="Primary service contract restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.6"),
                open_time=time(9, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=2,
                is_active=True,
            ),
            Restaurant(
                id="SC02",
                name="Other Bistro",
                city="Mumbai",
                cuisine="North Indian",
                description="Secondary restaurant for cross-restaurant test.",
                lat=Decimal("19.076000"),
                lng=Decimal("72.877700"),
                rating=Decimal("4.2"),
                open_time=time(9, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=3,
                is_active=True,
            ),
            Restaurant(
                id="SC03",
                name="Closed Bistro",
                city="Bengaluru",
                cuisine="Indian",
                description="Closed restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("4.0"),
                open_time=time(9, 0),
                close_time=time(23, 0),
                is_open=False,
                price_band=1,
                is_active=True,
            ),
            Restaurant(
                id="SC04",
                name="Inactive Bistro",
                city="Bengaluru",
                cuisine="Indian",
                description="Inactive restaurant.",
                lat=Decimal("12.971600"),
                lng=Decimal("77.594600"),
                rating=Decimal("3.8"),
                open_time=time(9, 0),
                close_time=time(23, 0),
                is_open=True,
                price_band=1,
                is_active=False,
            ),
        ]
    )
    db_session.add_all(
        [
            Dish(
                id="SDC01",
                restaurant_id="SC01",
                name="Jain Idli",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("200.00"),
                prep_minutes=10,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="SDC02",
                restaurant_id="SC01",
                name="Peanut Chutney Bowl",
                veg_type="veg",
                jain_friendly=True,
                spice_level=2,
                price=Decimal("150.00"),
                prep_minutes=10,
                rating=Decimal("4.3"),
                is_available=True,
            ),
            Dish(
                id="SDC03",
                restaurant_id="SC01",
                name="Royal Banquet",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("2500.00"),
                prep_minutes=25,
                rating=Decimal("4.9"),
                is_available=True,
            ),
            Dish(
                id="SDC04",
                restaurant_id="SC01",
                name="Chicken Curry",
                veg_type="nonveg",
                jain_friendly=False,
                spice_level=3,
                price=Decimal("350.00"),
                prep_minutes=20,
                rating=Decimal("4.4"),
                is_available=True,
            ),
            Dish(
                id="SDC05",
                restaurant_id="SC02",
                name="Dal Makhani",
                veg_type="veg",
                jain_friendly=False,
                spice_level=1,
                price=Decimal("280.00"),
                prep_minutes=20,
                rating=Decimal("4.2"),
                is_available=True,
            ),
            Dish(
                id="SDC06",
                restaurant_id="SC01",
                name="Unavailable Dish",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("120.00"),
                prep_minutes=10,
                rating=Decimal("4.0"),
                is_available=False,
            ),
        ]
    )
    db_session.flush()
    db_session.add(DishAllergen(dish_id="SDC02", allergen_code="peanut"))
    db_session.commit()


@pytest.mark.db
def test_direct_service_contracts_end_to_end_without_fastapi(
    db_session: Session,
) -> None:
    _seed_contract_catalog(db_session)

    # F. Restaurant & menu service contracts
    rest_list = restaurant_service.list_restaurants(
        db_session, city="Bengaluru", sort_by="rating", sort_order="desc", limit=10
    )
    assert [r.id for r in rest_list.items] == ["SC01", "SC03"]  # SC04 inactive excluded
    with pytest.raises(RestaurantNotFoundError) as exc_info:
        restaurant_service.get_restaurant_detail(db_session, "SC04")
    assert exc_info.value.code == "RESTAURANT_NOT_FOUND"

    menu = dish_service.get_restaurant_menu(
        db_session, "SC01", exclude_allergen=["peanut"], sort_by="price", sort_order="asc"
    )
    assert "SDC02" not in [d.id for d in menu.items]
    assert "SDC06" not in [d.id for d in menu.items]  # unavailable excluded
    with pytest.raises(UnknownAllergenError) as exc_info:
        dish_service.get_restaurant_menu(db_session, "SC01", exclude_allergen=["sesame"])
    assert exc_info.value.code == "UNKNOWN_ALLERGEN"
    with pytest.raises(DishNotFoundError):
        dish_service.get_dish_detail(db_session, "SDC06")

    # E. Authentication + A. Profile contracts
    t0 = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
    tok_a = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="veg", allergens=["peanut"], city="Bengaluru", budget=500),
        now=t0,
    )
    user_a = tok_a.user_id
    tok_b = profile_service.create_profile(
        db_session,
        ProfileCreateRequest(diet="nonveg", allergens=[], city="Mumbai", budget=1000),
    )
    user_b = tok_b.user_id

    # Authenticate fresh -> updates NULL last_used_at; inside 5-min -> zero commits
    au_a = auth_service.authenticate_bearer_token(
        db_session, tok_a.access_token, now=t0 + timedelta(seconds=1)
    )
    assert au_a.user_id == user_a
    with patch.object(db_session, "commit", side_effect=AssertionError("no commit")):
        auth_service.authenticate_bearer_token(
            db_session, tok_a.access_token, now=t0 + timedelta(minutes=2)
        )

    # Profile ownership & mandatory actor checks
    assert (
        profile_service.get_profile(db_session, user_a, actor_user_id=user_a).city
        == "Bengaluru"
    )
    updated_prof = profile_service.update_profile(
        db_session,
        user_a,
        ProfileUpdateRequest(diet="veg", allergens=["peanut"], city="Bengaluru", budget=500),
        actor_user_id=user_a,
    )
    assert updated_prof.budget == 500.0
    with pytest.raises(TypeError):
        profile_service.get_profile(db_session, user_a)  # type: ignore[call-arg]
    with pytest.raises(ProfileAccessDeniedError) as exc_info:
        profile_service.get_profile(db_session, user_a, actor_user_id=user_b)
    assert exc_info.value.code == "PROFILE_ACCESS_DENIED"

    # B. Cart contracts: add, update, remove, clear, ownership, diet, allergen, version
    with pytest.raises(DietaryRestrictionError) as exc_info:
        cart_service.add_item(db_session, user_a, dish_id="SDC04", quantity=1)
    assert exc_info.value.code == "DIET_VIOLATION"
    with pytest.raises(DietaryRestrictionError) as exc_info:
        cart_service.add_item(db_session, user_a, dish_id="SDC02", quantity=1)
    assert exc_info.value.code == "ALLERGEN_VIOLATION"

    c1 = cart_service.add_item(db_session, user_a, dish_id="SDC01", quantity=1)
    item_a = c1.items[0].id
    with pytest.raises(CartConflictError) as exc_info:
        cart_service.add_item(db_session, user_a, dish_id="SDC05", quantity=1)
    assert exc_info.value.code == "CROSS_RESTAURANT_CART"
    with pytest.raises(CartConflictError) as exc_info:
        cart_service.update_item_quantity(
            db_session, user_a, item_a, quantity=2, expected_version=999
        )
    assert exc_info.value.code == "CART_VERSION_CONFLICT"
    with pytest.raises(CartItemNotFoundError):
        cart_service.update_item_quantity(db_session, user_b, item_a, quantity=2)

    # Restaurant closed revalidation on increase
    sc01 = db_session.get(Restaurant, "SC01")
    assert sc01 is not None
    sc01.is_open = False
    db_session.commit()
    with pytest.raises(CartConflictError) as exc_info:
        cart_service.update_item_quantity(db_session, user_a, item_a, quantity=2)
    assert exc_info.value.code == "RESTAURANT_CLOSED"
    sc01.is_open = True
    db_session.commit()

    # Remove & clear
    c_removed = cart_service.remove_item(db_session, user_a, item_a)
    assert c_removed.restaurant_id is None
    assert c_removed.items == []
    cart_service.add_item(db_session, user_a, dish_id="SDC01", quantity=1)
    c_cleared = cart_service.clear_cart(db_session, user_a)
    assert c_cleared.items == []

    # C. Checkout & high-value orders + price drift + failed placement keeps preview
    cart_service.add_item(db_session, user_a, dish_id="SDC03", quantity=1)
    hv_prev = order_service.create_preview(db_session, user_a, now=t0)
    assert hv_prev.requires_high_value_confirm is True
    assert hv_prev.exceeds_budget is True
    assert hv_prev.budget_remaining == -2000.0

    with pytest.raises(PreviewNotFoundError):
        order_service.place_order(
            db_session,
            user_a,
            preview_id=uuid4(),
            confirmation_token="bad",
            now=t0 + timedelta(seconds=1),
        )
    with pytest.raises(OrderConflictError) as exc_info:
        order_service.place_order(
            db_session,
            user_a,
            preview_id=hv_prev.preview_id,
            confirmation_token=hv_prev.confirmation_token,
            now=t0 + timedelta(minutes=11),
        )
    assert exc_info.value.code == "PREVIEW_EXPIRED"

    with pytest.raises(HighValueConfirmationRequiredError) as exc_info:
        order_service.place_order(
            db_session,
            user_a,
            preview_id=hv_prev.preview_id,
            confirmation_token=hv_prev.confirmation_token,
            high_value_confirmation_token="hv_wrong",
            now=t0 + timedelta(seconds=1),
        )
    assert exc_info.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"

    # Price drift check
    banquet = db_session.get(Dish, "SDC03")
    assert banquet is not None
    banquet.price = Decimal("2600.00")
    db_session.commit()
    with pytest.raises(OrderConflictError) as exc_info:
        order_service.place_order(
            db_session,
            user_a,
            preview_id=hv_prev.preview_id,
            confirmation_token=hv_prev.confirmation_token,
            high_value_confirmation_token=hv_prev.high_value_confirmation_token,
            now=t0 + timedelta(seconds=2),
        )
    assert exc_info.value.code == "PRICE_DRIFT"
    banquet.price = Decimal("2500.00")
    db_session.commit()

    # Valid high-value order placement succeeds (preview wasn't consumed by failed attempts!)
    placed = order_service.place_order(
        db_session,
        user_a,
        preview_id=hv_prev.preview_id,
        confirmation_token=hv_prev.confirmation_token,
        high_value_confirmation_token=hv_prev.high_value_confirmation_token,
        now=t0 + timedelta(seconds=3),
    )
    assert placed.high_value_confirmed is True
    assert placed.items[0].unit_price == 2500.0
    banquet.price = Decimal("9999.00")
    db_session.commit()
    assert order_service.get_order(db_session, user_a, placed.id).items[0].unit_price == 2500.0

    # D. Lifecycle & simulator guards
    order_service.validate_order_transition("confirmed", "preparing")
    with pytest.raises(InvalidOrderTransitionError):
        order_service.validate_order_transition("confirmed", "delivered")
    with pytest.raises(SimulatorDisabledError):
        order_service.simulate_next_order_status(
            db_session,
            placed.id,
            actor=au_a,
            settings=Settings(
                database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
                enable_order_simulator=False,
                _env_file=None,
            ),
        )
    non_eval = AuthenticatedUser(
        user_id=user_a,
        token_id=uuid4(),
        role="customer",
        is_eval_user=False,
        token_scope="api",
        expires_at=t0 + timedelta(hours=1),
    )
    sim_on = Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
        enable_order_simulator=True,
        _env_file=None,
    )
    with pytest.raises(SimulatorAccessDeniedError):
        order_service.simulate_next_order_status(
            db_session, placed.id, actor=non_eval, settings=sim_on
        )
    with pytest.raises(OrderNotFoundError):
        order_service.cancel_order(db_session, user_b, placed.id)

    s1 = order_service.simulate_next_order_status(
        db_session, placed.id, actor=au_a, settings=sim_on, now=t0 + timedelta(seconds=10)
    )
    s2 = order_service.simulate_next_order_status(
        db_session, placed.id, actor=au_a, settings=sim_on, now=t0 + timedelta(seconds=20)
    )
    s3 = order_service.simulate_next_order_status(
        db_session, placed.id, actor=au_a, settings=sim_on, now=t0 + timedelta(seconds=30)
    )
    s4 = order_service.simulate_next_order_status(
        db_session, placed.id, actor=au_a, settings=sim_on, now=t0 + timedelta(seconds=40)
    )
    assert (s1.status, s2.status, s3.status, s4.advanced) == (
        "preparing",
        "out_for_delivery",
        "delivered",
        False,
    )
    assert (
        s3.order.created_at
        <= s3.order.preparing_at
        <= s3.order.out_for_delivery_at
        <= s3.order.delivered_at
    )

    # Token revoke + post-revoke failure
    auth_service.revoke_current_token(db_session, au_a, now=t0 + timedelta(seconds=50))
    with pytest.raises(AuthenticationError) as exc_info:
        auth_service.authenticate_bearer_token(
            db_session, tok_a.access_token, now=t0 + timedelta(seconds=51)
        )
    assert exc_info.value.code == "TOKEN_REVOKED"
    assert isinstance(exc_info.value, DomainError)


@pytest.mark.db
def test_concurrent_brand_new_cart_creation_no_duplicate_active_carts(
    test_engine: Engine,
) -> None:
    """Two simultaneous first-ever `add_item` calls produce exactly 1 active cart."""
    session_factory = create_session_factory(test_engine)
    rest_id = "SC_NEW"
    dish_id = "SDC_NEW"
    user_id: UUID | None = None

    with session_factory() as setup:
        setup.add(
            Restaurant(
                id=rest_id,
                name="First Cart Bistro",
                city="Bengaluru",
                cuisine="Indian",
                description="Concurrent brand-new cart creation test.",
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
                name="Poha",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("90.00"),
                prep_minutes=10,
                rating=Decimal("4.3"),
                is_available=True,
            )
        )
        user = User(role="eval_user", is_eval_user=True, is_active=True)
        setup.add(user)
        setup.flush()
        user_id = user.id
        setup.add(UserProfile(user_id=user.id, diet="veg", city="Bengaluru"))
        setup.commit()

    try:
        assert user_id is not None
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            with session_factory() as ws:
                barrier.wait(timeout=5)
                try:
                    cart_service.add_item(ws, user_id, dish_id=dish_id, quantity=1)
                    res = "ok"
                except CartConflictError:
                    res = "conflict"
                with lock:
                    outcomes.append(res)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert sorted(outcomes) == ["conflict", "ok"]
        with session_factory() as verify:
            active_carts = verify.scalar(
                select(func.count(Cart.id)).where(
                    Cart.user_id == user_id, Cart.status == "active"
                )
            )
            cart_items = verify.scalar(
                select(func.count(CartItem.id))
                .join(Cart, CartItem.cart_id == Cart.id)
                .where(Cart.user_id == user_id)
            )
            assert active_carts == 1
            assert cart_items == 1
    finally:
        with session_factory() as cleanup:
            if user_id is not None:
                cids = list(
                    cleanup.scalars(select(Cart.id).where(Cart.user_id == user_id))
                )
                if cids:
                    cleanup.execute(delete(CartItem).where(CartItem.cart_id.in_(cids)))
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
