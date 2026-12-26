"""Live PostgreSQL constraint verification tests against the isolated test DB."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Allergen,
    AuthToken,
    Cart,
    CartItem,
    Dish,
    Order,
    OrderItem,
    OrderPreview,
    Restaurant,
    User,
    UserProfile,
)

HEX_A = "a" * 64
HEX_B = "b" * 64
HEX_C = "c" * 64


def _make_restaurant(session: Session, rid: str = "RT01", is_open: bool = True) -> Restaurant:
    r = Restaurant(
        id=rid,
        name=f"Test Rest {rid}",
        city="Bengaluru",
        cuisine="South Indian",
        description="Clean description.",
        lat=Decimal("12.971600"),
        lng=Decimal("77.594600"),
        rating=Decimal("4.2"),
        open_time=time(10, 0),
        close_time=time(23, 0),
        is_open=is_open,
        price_band=2,
    )
    session.add(r)
    session.flush()
    return r


def _make_dish(
    session: Session,
    did: str = "DT001",
    rid: str = "RT01",
    *,
    name: str = "Masala Dosa",
    veg_type: str = "veg",
    jain_friendly: bool = False,
    spice_level: int = 2,
    price: Decimal = Decimal("250.00"),
    rating: Decimal = Decimal("4.0"),
) -> Dish:
    d = Dish(
        id=did,
        restaurant_id=rid,
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=spice_level,
        price=price,
        prep_minutes=15,
        rating=rating,
    )
    session.add(d)
    session.flush()
    return d


def _make_user(
    session: Session,
    *,
    email: str | None = None,
    password_hash: str | None = None,
    is_eval_user: bool = True,
    role: str = "eval_user",
    diet: str = "veg",
    city: str = "Bengaluru",
    budget: Decimal | None = None,
) -> User:
    u = User(
        email=email,
        password_hash=password_hash,
        is_eval_user=is_eval_user,
        role=role,
    )
    session.add(u)
    session.flush()
    profile = UserProfile(user_id=u.id, diet=diet, city=city, budget=budget)
    session.add(profile)
    session.flush()
    return u


def _make_cart(session: Session, user_id, rid: str | None = None, status: str = "active") -> Cart:
    c = Cart(user_id=user_id, restaurant_id=rid, status=status)
    session.add(c)
    session.flush()
    return c


def _make_preview(
    session: Session,
    cart: Cart,
    *,
    token_hash: str = HEX_A,
    user_id=None,
    restaurant_id: str | None = None,
    subtotal: Decimal = Decimal("250.00"),
) -> OrderPreview:
    now = datetime.now(UTC)
    p = OrderPreview(
        token_hash=token_hash,
        user_id=user_id or cart.user_id,
        cart_id=cart.id,
        restaurant_id=restaurant_id or cart.restaurant_id,
        cart_version=cart.version,
        cart_hash=HEX_B,
        items_snapshot=[{"dish_id": "DT001", "qty": 1}],
        subtotal=subtotal,
        delivery_fee=Decimal("0.00"),
        tax_amount=Decimal("0.00"),
        total_amount=subtotal,
        eta_minutes=25,
        requires_high_value_confirm=subtotal > Decimal("2000.00"),
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    session.add(p)
    session.flush()
    return p


@pytest.mark.db
def test_valid_user_diets_and_invalid_diet_rejected(db_session: Session) -> None:
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        _make_user(db_session, diet=diet)

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_user(db_session, diet="egg")


@pytest.mark.db
def test_invalid_dish_veg_type_and_jain_nonveg_rejected(db_session: Session) -> None:
    _make_restaurant(db_session)
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_dish(db_session, "DT901", veg_type="eggetarian")

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_dish(db_session, "DT902", veg_type="nonveg", jain_friendly=True)

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_dish(db_session, "DT903", veg_type="egg", jain_friendly=True)


@pytest.mark.db
def test_duplicate_dish_names_allowed_and_spice_zero_allowed(db_session: Session) -> None:
    _make_restaurant(db_session)
    d1 = _make_dish(db_session, "DT101", name="Rava Upma", spice_level=0, price=Decimal("100.00"))
    d2 = _make_dish(db_session, "DT102", name="Rava Upma", spice_level=3, price=Decimal("150.00"))
    assert d1.id != d2.id


@pytest.mark.db
@pytest.mark.parametrize(
    "kwargs",
    [
        {"did": "DT801", "price": Decimal("-10.00")},
        {"did": "DT802", "price": Decimal("0.00")},
        {"did": "DT803", "rating": Decimal("5.1")},
        {"did": "DT804", "rating": Decimal("-0.1")},
        {"did": "DT805", "spice_level": -1},
        {"did": "DT806", "spice_level": 6},
    ],
)
def test_dish_numeric_constraints(db_session: Session, kwargs: dict) -> None:
    _make_restaurant(db_session)
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_dish(db_session, **kwargs)


@pytest.mark.db
def test_invalid_coordinates_budget_and_token_hash_rejected(db_session: Session) -> None:
    u = _make_user(db_session, budget=None)

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Restaurant(
                    id="RT99",
                    name="Bad Coords",
                    city="Pune",
                    cuisine="Healthy",
                    description="",
                    lat=Decimal("91.000000"),
                    lng=Decimal("73.000000"),
                    rating=Decimal("4.0"),
                    open_time=time(10, 0),
                    close_time=time(22, 0),
                    price_band=2,
                )
            )
            db_session.flush()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_user(db_session, budget=Decimal("0.00"))

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            u2 = _make_user(db_session)
            p = db_session.get(UserProfile, u2.id)
            assert p is not None
            p.delivery_lat = Decimal("12.900000")
            db_session.flush()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            now = datetime.now(UTC)
            db_session.add(
                AuthToken(
                    user_id=u.id,
                    token_hash="not-a-valid-sha256-hex",
                    token_scope="eval",
                    created_at=now,
                    expires_at=now + timedelta(hours=1),
                )
            )
            db_session.flush()


@pytest.mark.db
def test_cart_status_quantity_unique_active_and_duplicate_dish(db_session: Session) -> None:
    _make_restaurant(db_session, "RT01")
    d = _make_dish(db_session, "DT001", "RT01")
    u = _make_user(db_session)

    cart = _make_cart(db_session, u.id, rid="RT01", status="active")

    # Duplicate active cart forbidden.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_cart(db_session, u.id, rid=None, status="active")

    # Historical checked_out cart allowed alongside active.
    _make_cart(db_session, u.id, rid="RT01", status="checked_out")

    # Invalid cart status rejected.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_cart(db_session, u.id, rid=None, status="bogus")

    # Invalid quantities rejected.
    for bad_qty in (0, -2, 101):
        with pytest.raises(IntegrityError):
            with db_session.begin_nested():
                db_session.add(
                    CartItem(cart_id=cart.id, restaurant_id="RT01", dish_id=d.id, quantity=bad_qty)
                )
                db_session.flush()

    # Valid item + duplicate cart-dish entry rejected.
    db_session.add(CartItem(cart_id=cart.id, restaurant_id="RT01", dish_id=d.id, quantity=2))
    db_session.flush()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(CartItem(cart_id=cart.id, restaurant_id="RT01", dish_id=d.id, quantity=1))
            db_session.flush()


@pytest.mark.db
def test_cart_restaurant_and_empty_cart_composite_fk_guards(db_session: Session) -> None:
    _make_restaurant(db_session, "RT01")
    _make_restaurant(db_session, "RT02")
    _make_dish(db_session, "DT001", "RT01")
    d2 = _make_dish(db_session, "DT002", "RT02")
    u = _make_user(db_session)

    empty_cart = _make_cart(db_session, u.id, rid=None)
    # Inserting into empty NULL-restaurant cart must fail.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CartItem(cart_id=empty_cart.id, restaurant_id="RT01", dish_id="DT001", quantity=1)
            )
            db_session.flush()

    empty_cart.restaurant_id = "RT01"
    db_session.flush()
    # Cross-restaurant dish in cart must fail.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CartItem(cart_id=empty_cart.id, restaurant_id="RT01", dish_id=d2.id, quantity=1)
            )
            db_session.flush()


@pytest.mark.db
def test_preview_and_order_composite_fk_and_high_value_rules(db_session: Session) -> None:
    _make_restaurant(db_session, "RT01")
    _make_restaurant(db_session, "RT02")
    d = _make_dish(db_session, "DT001", "RT01", price=Decimal("250.00"))
    u1 = _make_user(db_session)
    u2 = _make_user(db_session)
    c1 = _make_cart(db_session, u1.id, rid="RT01")

    # Preview with wrong user fails.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_preview(db_session, c1, token_hash=HEX_A, user_id=u2.id)

    # Preview with wrong restaurant fails.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            _make_preview(db_session, c1, token_hash=HEX_A, restaurant_id="RT02")

    # High-value > 2000 order without confirmation fails.
    p_high = _make_preview(db_session, c1, token_hash=HEX_A, subtotal=Decimal("2000.01"))
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Order(
                    user_id=u1.id,
                    restaurant_id="RT01",
                    source_cart_id=c1.id,
                    preview_id=p_high.id,
                    subtotal=Decimal("2000.01"),
                    total_amount=Decimal("2000.01"),
                    eta_minutes_snapshot=25,
                    high_value_confirmed=False,
                )
            )
            db_session.flush()

    # Exact 2000.00 does NOT require high_value_confirmed.
    p_exact = _make_preview(db_session, c1, token_hash=HEX_C, subtotal=Decimal("2000.00"))
    # Mismatched user_id with source_cart_id=NULL MUST still fail (MATCH SIMPLE guard).
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Order(
                    user_id=u2.id,
                    restaurant_id="RT01",
                    source_cart_id=None,
                    preview_id=p_exact.id,
                    subtotal=Decimal("2000.00"),
                    total_amount=Decimal("2000.00"),
                    eta_minutes_snapshot=25,
                    high_value_confirmed=False,
                )
            )
            db_session.flush()

    order = Order(
        user_id=u1.id,
        restaurant_id="RT01",
        source_cart_id=c1.id,
        preview_id=p_exact.id,
        subtotal=Decimal("2000.00"),
        total_amount=Decimal("2000.00"),
        eta_minutes_snapshot=25,
        high_value_confirmed=False,
    )
    db_session.add(order)
    db_session.flush()

    # Cancelled order without cancelled_at must fail.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            order.status = "cancelled"
            db_session.flush()

    # Valid OrderItem snapshot works and duplicate dish/allergen codes stay clean.
    db_session.add(
        OrderItem(
            order_id=order.id,
            dish_id=d.id,
            quantity=8,
            dish_name_snapshot=d.name,
            unit_price_snapshot=Decimal("250.00"),
            line_total_snapshot=Decimal("2000.00"),
            veg_type_snapshot=d.veg_type,
            jain_friendly_snapshot=d.jain_friendly,
            allergens_snapshot=["dairy", "gluten"],
        )
    )
    db_session.flush()

    # Verify invalid allergen uppercase rejected on lookup table.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(Allergen(code="Peanut", display_name="Peanut Upper"))
            db_session.flush()
