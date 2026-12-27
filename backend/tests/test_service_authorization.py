"""Direct service-layer authorization tests (no FastAPI TestClient)."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import Dish, Restaurant
from app.schemas.auth import AuthenticatedUser, EvalTokenRequest
from app.schemas.profile import ProfileUpdateRequest
from app.services import auth_service, cart_service, order_service, profile_service
from app.services.order_service import (
    OrderNotFoundError,
    SimulatorAccessDeniedError,
    SimulatorDisabledError,
)
from app.services.profile_service import ProfileAccessDeniedError


def _seed_authz_catalog(db_session: Session) -> None:
    db_session.add(
        Restaurant(
            id="RA01",
            name="Authz Kitchen",
            city="Bengaluru",
            cuisine="Indian",
            description="Service authz test restaurant.",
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
            id="DA001",
            restaurant_id="RA01",
            name="Dosa",
            veg_type="veg",
            jain_friendly=True,
            spice_level=1,
            price=Decimal("100.00"),
            prep_minutes=10,
            rating=Decimal("4.5"),
            is_available=True,
        )
    )
    db_session.commit()


def _make_actor(
    user_id: UUID,
    *,
    role: str = "eval_user",
    is_eval_user: bool = True,
) -> AuthenticatedUser:
    return AuthenticatedUser(
        user_id=user_id,
        token_id=uuid4(),
        role=role,
        is_eval_user=is_eval_user,
        token_scope="eval" if is_eval_user else "api",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def _cfg(*, enable_sim: bool) -> Settings:
    return Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
        enable_order_simulator=enable_sim,
        _env_file=None,
    )


@pytest.mark.db
def test_profile_service_requires_explicit_actor_and_blocks_cross_user(
    db_session: Session,
) -> None:
    _seed_authz_catalog(db_session)
    u_a = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
    ).user_id
    u_b = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="nonveg", allergens=[], city="Mumbai", budget=800),
    ).user_id

    # Missing caller identity rejected (TypeError)
    with pytest.raises(TypeError):
        profile_service.get_profile(db_session, u_a)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        profile_service.update_profile(
            db_session,
            u_a,
            ProfileUpdateRequest(diet="veg", allergens=[], city="Pune", budget=400),
        )  # type: ignore[call-arg]

    # Explicit None at runtime also rejected
    with pytest.raises(ProfileAccessDeniedError):
        profile_service.get_profile(db_session, u_a, actor_user_id=None)  # type: ignore[arg-type]
    with pytest.raises(ProfileAccessDeniedError):
        profile_service.update_profile(
            db_session,
            u_a,
            ProfileUpdateRequest(diet="veg", allergens=[], city="Pune", budget=400),
            actor_user_id=None,  # type: ignore[arg-type]
        )

    # Owner allowed
    assert profile_service.get_profile(db_session, u_a, actor_user_id=u_a).city == "Bengaluru"

    # Cross-user read & update denied
    with pytest.raises(ProfileAccessDeniedError) as exc_info:
        profile_service.get_profile(db_session, u_a, actor_user_id=u_b)
    assert exc_info.value.code == "PROFILE_ACCESS_DENIED"

    with pytest.raises(ProfileAccessDeniedError) as exc_info:
        profile_service.update_profile(
            db_session,
            u_a,
            ProfileUpdateRequest(diet="veg", allergens=[], city="Delhi", budget=900),
            actor_user_id=u_b,
        )
    assert exc_info.value.code == "PROFILE_ACCESS_DENIED"
    assert profile_service.get_profile(db_session, u_a, actor_user_id=u_a).city == "Bengaluru"


@pytest.mark.db
def test_order_and_simulator_service_authorization_and_guards(
    db_session: Session,
) -> None:
    _seed_authz_catalog(db_session)
    u_a = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
    ).user_id
    u_b = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
    ).user_id

    cart_service.add_item(db_session, u_a, dish_id="DA001", quantity=1)
    preview = order_service.create_preview(db_session, u_a)
    order = order_service.place_order(
        db_session,
        u_a,
        preview_id=preview.preview_id,
        confirmation_token=preview.confirmation_token,
    )

    # Owner allowed for read, track
    assert order_service.get_order(db_session, u_a, order.id).id == order.id
    assert order_service.track_order(db_session, u_a, order.id).order_id == order.id

    # Cross-user order read, track, cancel denied
    with pytest.raises(OrderNotFoundError):
        order_service.get_order(db_session, u_b, order.id)
    with pytest.raises(OrderNotFoundError):
        order_service.track_order(db_session, u_b, order.id)
    with pytest.raises(OrderNotFoundError):
        order_service.cancel_order(db_session, u_b, order.id)

    # Missing caller identity rejected by user-facing advance & simulator APIs
    with pytest.raises(TypeError):
        order_service.advance_order_status(db_session, order.id)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        order_service.simulate_next_order_status(db_session, order.id)  # type: ignore[call-arg]

    # Passing None at runtime cannot bypass ownership check
    with pytest.raises(OrderNotFoundError):
        order_service.advance_order_status(db_session, order.id, user_id=None)  # type: ignore[arg-type]

    # Simulator disabled guard enforced inside service layer (no HTTP needed)
    with pytest.raises(SimulatorDisabledError) as exc_info:
        order_service.simulate_next_order_status(
            db_session,
            order.id,
            actor=_make_actor(u_a),
            settings=_cfg(enable_sim=False),
        )
    assert exc_info.value.code == "SIMULATOR_DISABLED"

    # Non-eval customer / role mismatch blocked inside service layer
    for bad_actor in (
        _make_actor(u_a, role="customer", is_eval_user=False),
        _make_actor(u_a, role="customer", is_eval_user=True),
        _make_actor(u_a, role="eval_user", is_eval_user=False),
        None,
    ):
        with pytest.raises(SimulatorAccessDeniedError) as exc_info:
            order_service.simulate_next_order_status(
                db_session,
                order.id,
                actor=bad_actor,  # type: ignore[arg-type]
                settings=_cfg(enable_sim=True),
            )
        assert exc_info.value.code == "SIMULATOR_ACCESS_DENIED"

    # Cross-user eval actor blocked from advancing user A's order
    with pytest.raises(OrderNotFoundError):
        order_service.simulate_next_order_status(
            db_session,
            order.id,
            actor=_make_actor(u_b),
            settings=_cfg(enable_sim=True),
        )
    with pytest.raises(OrderNotFoundError):
        order_service.advance_order_status(db_session, order.id, user_id=u_b)

    # Valid owner eval actor advances order cleanly
    res = order_service.simulate_next_order_status(
        db_session,
        order.id,
        actor=_make_actor(u_a),
        settings=_cfg(enable_sim=True),
    )
    assert res.advanced is True
    assert res.status == "preparing"

    # Internal fulfillment function stays explicitly separated for system use
    res_int = order_service.internal_advance_order_status(db_session, order.id)
    assert res_int.status == "out_for_delivery"
