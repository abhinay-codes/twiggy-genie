"""Tests for Phase 4.3 Order Lifecycle State Machine, Timestamps, Simulator & Concurrency."""

from __future__ import annotations

import threading
from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import create_session_factory, get_db
from app.core.security import generate_opaque_token, hash_token
from app.main import create_app
from app.schemas.auth import AuthenticatedUser
from app.models import (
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
    UserProfileAllergen,
)
from app.services import cart_service, order_service
from app.services.order_service import (
    ORDER_ALLOWED_TRANSITIONS,
    InvalidOrderTransitionError,
    OrderNotFoundError,
    validate_order_transition,
)


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_sim_catalog(db_session: Session) -> None:
    db_session.add(
        Restaurant(
            id="RS01",
            name="Simulator Kitchen",
            city="Bengaluru",
            cuisine="South Indian",
            description="Phase 4.3 simulator test restaurant.",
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
            id="DS001",
            restaurant_id="RS01",
            name="Masala Dosa",
            veg_type="veg",
            jain_friendly=False,
            spice_level=2,
            price=Decimal("180.00"),
            prep_minutes=15,
            rating=Decimal("4.6"),
            is_available=True,
        )
    )
    db_session.commit()


def _create_eval_order(
    client: TestClient,
) -> tuple[UUID, dict[str, str], str]:
    tok_resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    )
    assert tok_resp.status_code == 201, tok_resp.text
    tok = tok_resp.json()
    headers = {"Authorization": f"Bearer {tok['access_token']}"}
    assert (
        client.post(
            "/api/cart/items",
            headers=headers,
            json={"dish_id": "DS001", "quantity": 1},
        ).status_code
        == 200
    )
    prev = client.post("/api/checkout/preview", headers=headers).json()
    order_resp = client.post(
        "/api/orders",
        headers=headers,
        json={
            "preview_id": prev["preview_id"],
            "confirmation_token": prev["confirmation_token"],
        },
    )
    assert order_resp.status_code == 201, order_resp.text
    return UUID(tok["user_id"]), headers, order_resp.json()["id"]


def test_state_machine_allowed_and_forbidden_transitions() -> None:
    statuses = ["confirmed", "preparing", "out_for_delivery", "delivered", "cancelled"]
    expected_allowed = {
        ("confirmed", "preparing"),
        ("confirmed", "cancelled"),
        ("preparing", "out_for_delivery"),
        ("out_for_delivery", "delivered"),
    }
    for src in statuses:
        for dst in statuses:
            if (src, dst) in expected_allowed:
                validate_order_transition(src, dst)
            else:
                with pytest.raises(InvalidOrderTransitionError):
                    validate_order_transition(src, dst)

    # Ensure no unknown statuses slipped into map
    assert set(ORDER_ALLOWED_TRANSITIONS.keys()) == set(statuses)


def _eval_actor(user_id: UUID) -> AuthenticatedUser:
    now_ts = datetime.now(UTC)
    return AuthenticatedUser(
        user_id=user_id,
        token_id=uuid4(),
        role="eval_user",
        is_eval_user=True,
        token_scope="eval",
        expires_at=now_ts + timedelta(hours=24),
    )


def _sim_enabled_settings() -> Settings:
    return Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
        enable_order_simulator=True,
        _env_file=None,
    )


@pytest.mark.db
def test_simulator_sequential_steps_timestamps_terminal_and_historical_nulls(
    db_session: Session,
) -> None:
    _seed_sim_catalog(db_session)
    client = _client_for_session(db_session)
    user_id, headers, order_id_str = _create_eval_order(client)
    order_id = UUID(order_id_str)
    actor = _eval_actor(user_id)
    sim_cfg = _sim_enabled_settings()

    # Historical orders with NULL lifecycle timestamps remain valid
    order_row = db_session.get(Order, order_id)
    assert order_row is not None
    assert order_row.preparing_at is None
    assert order_row.out_for_delivery_at is None
    assert order_row.delivered_at is None

    # DB CHECK rejects out-of-order lifecycle timestamps
    order_row.preparing_at = order_row.created_at + timedelta(seconds=10)
    order_row.out_for_delivery_at = order_row.created_at + timedelta(seconds=5)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Step 1: confirmed -> preparing
    t1 = datetime.now(UTC) + timedelta(seconds=5)
    s1 = order_service.simulate_next_order_status(
        db_session, order_id, actor=actor, settings=sim_cfg, now=t1
    )
    assert s1.advanced is True
    assert s1.previous_status == "confirmed"
    assert s1.status == "preparing"
    assert s1.order.preparing_at is not None
    assert s1.order.preparing_at.tzinfo == UTC
    assert s1.order.out_for_delivery_at is None
    assert s1.order.delivered_at is None

    # Cancellation after preparing is forbidden
    with pytest.raises(InvalidOrderTransitionError):
        order_service.cancel_order(db_session, user_id, order_id)

    # Step 2: preparing -> out_for_delivery (earlier timestamp clamped chronologically)
    t2_earlier = t1 - timedelta(seconds=2)
    s2 = order_service.simulate_next_order_status(
        db_session, order_id, actor=actor, settings=sim_cfg, now=t2_earlier
    )
    assert s2.advanced is True
    assert s2.previous_status == "preparing"
    assert s2.status == "out_for_delivery"
    assert s2.order.preparing_at == s1.order.preparing_at  # never overwritten
    assert s2.order.out_for_delivery_at is not None
    assert s2.order.out_for_delivery_at >= s2.order.preparing_at
    assert s2.order.delivered_at is None

    # Step 3: out_for_delivery -> delivered
    t3 = t1 + timedelta(seconds=10)
    s3 = order_service.simulate_next_order_status(
        db_session, order_id, actor=actor, settings=sim_cfg, now=t3
    )
    assert s3.advanced is True
    assert s3.previous_status == "out_for_delivery"
    assert s3.status == "delivered"
    assert s3.order.preparing_at == s1.order.preparing_at
    assert s3.order.out_for_delivery_at == s2.order.out_for_delivery_at
    assert s3.order.delivered_at is not None
    assert s3.order.delivered_at >= s3.order.out_for_delivery_at

    # Tracking timeline exposes real UTC timestamps for every milestone
    track = client.get(f"/api/orders/{order_id_str}/track", headers=headers).json()
    assert track["status"] == "delivered"
    assert track["can_cancel"] is False
    assert all(step["timestamp"] is not None for step in track["timeline"])
    assert all(step["timestamp"].endswith("Z") for step in track["timeline"])

    # Step 4: delivered does NOT advance (timestamps unchanged)
    s4 = order_service.simulate_next_order_status(
        db_session,
        order_id,
        actor=actor,
        settings=sim_cfg,
        now=t3 + timedelta(minutes=5),
    )
    assert s4.advanced is False
    assert s4.previous_status == "delivered"
    assert s4.status == "delivered"
    assert s4.order.delivered_at == s3.order.delivered_at

    # Direct advance_order_status on delivered raises InvalidOrderTransitionError
    with pytest.raises(InvalidOrderTransitionError):
        order_service.advance_order_status(db_session, order_id, user_id=user_id)

    # Cancelled orders never advance
    u2, h2, oid2 = _create_eval_order(client)
    assert (
        client.post(f"/api/orders/{oid2}/cancel", headers=h2).status_code == 200
    )
    sc = order_service.simulate_next_order_status(
        db_session, UUID(oid2), actor=_eval_actor(u2), settings=sim_cfg
    )
    assert sc.advanced is False
    assert sc.status == "cancelled"
    assert sc.order.preparing_at is None
    with pytest.raises(InvalidOrderTransitionError):
        order_service.advance_order_status(db_session, UUID(oid2), user_id=u2)


@pytest.mark.db
def test_simulate_next_endpoint_guards_auth_and_body(db_session: Session) -> None:
    _seed_sim_catalog(db_session)
    client = _client_for_session(db_session)
    _u1, h1, oid1 = _create_eval_order(client)
    _u2, h2, _oid2 = _create_eval_order(client)

    # Default config has simulator disabled
    assert (
        Settings(
            database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db", _env_file=None
        ).enable_order_simulator
        is False
    )

    # Missing bearer token -> 401
    assert client.post(f"/api/orders/{oid1}/simulate-next").status_code == 401

    # Disabled by default -> 403
    disabled_cfg = Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
        enable_order_simulator=False,
        _env_file=None,
    )
    with patch("app.api.orders.get_settings", return_value=disabled_cfg):
        assert (
            client.post(f"/api/orders/{oid1}/simulate-next", headers=h1).status_code
            == 403
        )

    enabled_cfg = Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
        enable_order_simulator=True,
        _env_file=None,
    )
    with patch("app.api.orders.get_settings", return_value=enabled_cfg):
        # Arbitrary target status in body rejected with 422
        assert (
            client.post(
                f"/api/orders/{oid1}/simulate-next",
                headers=h1,
                json={"status": "delivered"},
            ).status_code
            == 422
        )

        # Normal customer (role='customer', is_eval_user=False) rejected with 403
        cust = User(
            email="cust_sim@example.com",
            password_hash="argon2-placeholder-hash",
            role="customer",
            is_eval_user=False,
            is_active=True,
        )
        db_session.add(cust)
        db_session.flush()
        raw_cust_tok = generate_opaque_token()
        now_ts = datetime.now(UTC)
        db_session.add(
            AuthToken(
                user_id=cust.id,
                token_hash=hash_token(raw_cust_tok),
                token_scope="api",
                created_at=now_ts,
                expires_at=now_ts + timedelta(hours=1),
            )
        )
        db_session.commit()
        cust_headers = {"Authorization": f"Bearer {raw_cust_tok}"}
        assert (
            client.post(
                f"/api/orders/{oid1}/simulate-next", headers=cust_headers
            ).status_code
            == 403
        )

        # Other eval user cannot advance user 1's order -> 404
        assert (
            client.post(f"/api/orders/{oid1}/simulate-next", headers=h2).status_code
            == 404
        )

        # Missing order -> 404
        assert (
            client.post(f"/api/orders/{uuid4()}/simulate-next", headers=h1).status_code
            == 404
        )

        # Valid eval user advances own order one step per call
        r1 = client.post(f"/api/orders/{oid1}/simulate-next", headers=h1)
        assert r1.status_code == 200
        assert r1.json()["advanced"] is True
        assert r1.json()["status"] == "preparing"

        r2 = client.post(f"/api/orders/{oid1}/simulate-next", headers=h1)
        assert r2.status_code == 200
        assert r2.json()["status"] == "out_for_delivery"

        r3 = client.post(f"/api/orders/{oid1}/simulate-next", headers=h1)
        assert r3.status_code == 200
        assert r3.json()["status"] == "delivered"

        r4 = client.post(f"/api/orders/{oid1}/simulate-next", headers=h1)
        assert r4.status_code == 200
        assert r4.json()["advanced"] is False
        assert r4.json()["status"] == "delivered"

    # Service raises OrderNotFoundError for missing order
    with pytest.raises(OrderNotFoundError):
        order_service.advance_order_status(db_session, uuid4(), user_id=uuid4())


@pytest.mark.db
def test_concurrent_advancement_and_cancel_vs_advance_on_postgres(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    rest_id = "RS_CONC"
    dish_id = "DS_CONC"
    user_id: UUID | None = None

    with session_factory() as setup:
        setup.add(
            Restaurant(
                id=rest_id,
                name="Race Sim Kitchen",
                city="Bengaluru",
                cuisine="Indian",
                description="Lifecycle concurrency test restaurant.",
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
                name="Idli Set",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("120.00"),
                prep_minutes=10,
                rating=Decimal("4.5"),
                is_available=True,
            )
        )
        user = User(role="eval_user", is_eval_user=True, is_active=True)
        setup.add(user)
        setup.flush()
        user_id = user.id
        setup.add(UserProfile(user_id=user.id, diet="veg", city="Bengaluru"))
        setup.commit()

    def _new_order() -> UUID:
        assert user_id is not None
        with session_factory() as s:
            cart_service.add_item(s, user_id, dish_id=dish_id, quantity=1)
        with session_factory() as s:
            p = order_service.create_preview(s, user_id)
        with session_factory() as s:
            o = order_service.place_order(
                s,
                user_id,
                preview_id=p.preview_id,
                confirmation_token=p.confirmation_token,
            )
        return o.id

    try:
        assert user_id is not None
        # 1. Three concurrent advance calls on a single confirmed order:
        # Must transition sequentially through preparing -> out_for_delivery -> delivered!
        oid_adv = _new_order()
        adv_barrier = threading.Barrier(3)
        adv_transitions: list[tuple[str, str]] = []
        lock = threading.Lock()

        def adv_worker() -> None:
            with session_factory() as ws:
                adv_barrier.wait(timeout=5)
                res = order_service.simulate_next_order_status(
                    ws,
                    oid_adv,
                    actor=_eval_actor(user_id),
                    settings=_sim_enabled_settings(),
                )
                with lock:
                    adv_transitions.append((res.previous_status, res.status))

        threads = [threading.Thread(target=adv_worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert sorted(adv_transitions) == [
            ("confirmed", "preparing"),
            ("out_for_delivery", "delivered"),
            ("preparing", "out_for_delivery"),
        ]
        with session_factory() as verify:
            final_ord = order_service.get_order(verify, user_id, oid_adv)
            assert final_ord.status == "delivered"
            assert final_ord.preparing_at is not None
            assert final_ord.out_for_delivery_at is not None
            assert final_ord.delivered_at is not None
            assert (
                final_ord.created_at
                <= final_ord.preparing_at
                <= final_ord.out_for_delivery_at
                <= final_ord.delivered_at
            )

        # 2. Concurrent cancel vs advance on confirmed order:
        oid_race = _new_order()
        race_barrier = threading.Barrier(2)
        outcomes: dict[str, str] = {}

        def cancel_worker() -> None:
            with session_factory() as ws:
                race_barrier.wait(timeout=5)
                try:
                    order_service.cancel_order(
                        ws, user_id, oid_race, reason="Race cancel"
                    )
                    res = "cancelled"
                except InvalidOrderTransitionError:
                    res = "rejected"
                with lock:
                    outcomes["cancel"] = res

        def sim_worker() -> None:
            with session_factory() as ws:
                race_barrier.wait(timeout=5)
                res = order_service.simulate_next_order_status(
                    ws,
                    oid_race,
                    actor=_eval_actor(user_id),
                    settings=_sim_enabled_settings(),
                )
                with lock:
                    outcomes["advance"] = "advanced" if res.advanced else "skipped"

        tc = threading.Thread(target=cancel_worker)
        ts = threading.Thread(target=sim_worker)
        tc.start()
        ts.start()
        tc.join(timeout=10)
        ts.join(timeout=10)

        with session_factory() as verify:
            ro = order_service.get_order(verify, user_id, oid_race)
            if outcomes["cancel"] == "cancelled":
                assert outcomes["advance"] == "skipped"
                assert ro.status == "cancelled"
                assert ro.cancelled_at is not None
                assert ro.preparing_at is None
            else:
                assert outcomes["cancel"] == "rejected"
                assert outcomes["advance"] == "advanced"
                assert ro.status == "preparing"
                assert ro.preparing_at is not None
                assert ro.cancelled_at is None
    finally:
        with session_factory() as cleanup:
            if user_id is not None:
                oids = list(
                    cleanup.scalars(select(Order.id).where(Order.user_id == user_id))
                )
                if oids:
                    cleanup.execute(delete(OrderItem).where(OrderItem.order_id.in_(oids)))
                cleanup.execute(delete(Order).where(Order.user_id == user_id))
                cleanup.execute(
                    delete(OrderPreview).where(OrderPreview.user_id == user_id)
                )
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
