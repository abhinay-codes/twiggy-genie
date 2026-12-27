"""Tests for Phase 4.4.4 repository cleanup and allergen filter validation."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import generate_opaque_token, hash_token
from app.main import create_app
from app.models import (
    Allergen,
    Dish,
    DishAllergen,
    Restaurant,
    User,
    UserProfile,
)
from app.repositories import (
    auth_repository,
    cart_repository,
    common,
    order_repository,
)
from app.services import cart_service, dish_service, order_service
from app.services.profile_service import UnknownAllergenError


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_repo_test_data(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="peanut", display_name="Peanut"),
        ]
    )
    db_session.add(
        Restaurant(
            id="RR01",
            name="Repo Bistro",
            city="Bengaluru",
            cuisine="Indian",
            description="Repository consistency test restaurant.",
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
                id="DR001",
                restaurant_id="RR01",
                name="Dal Fry",
                veg_type="veg",
                jain_friendly=True,
                spice_level=1,
                price=Decimal("150.00"),
                prep_minutes=10,
                rating=Decimal("4.5"),
                is_available=True,
            ),
            Dish(
                id="DR002",
                restaurant_id="RR01",
                name="Peanut Salad",
                veg_type="veg",
                jain_friendly=True,
                spice_level=0,
                price=Decimal("180.00"),
                prep_minutes=5,
                rating=Decimal("4.2"),
                is_available=True,
            ),
        ]
    )
    db_session.flush()
    db_session.add(DishAllergen(dish_id="DR002", allergen_code="peanut"))
    db_session.commit()


@pytest.mark.db
def test_menu_exclude_allergen_rejects_unknown_and_accepts_valid(
    db_session: Session,
) -> None:
    _seed_repo_test_data(db_session)
    client = _client_for_session(db_session)

    # Canonical helper validates exact codes
    assert common.get_valid_allergen_codes(db_session, []) == set()
    assert common.get_valid_allergen_codes(db_session, ["dairy", "unknown"]) == {"dairy"}

    # Unknown allergen code raises structured UnknownAllergenError in service layer
    with pytest.raises(UnknownAllergenError) as exc_info:
        dish_service.get_restaurant_menu(
            db_session, "RR01", exclude_allergen=["peanuts", "dairy"]
        )
    assert exc_info.value.code == "UNKNOWN_ALLERGEN"
    assert exc_info.value.details["unknown_allergens"] == ["peanuts"]

    # REST returns 400 with clear message for unknown exclude_allergen
    bad_resp = client.get(
        "/api/restaurants/RR01/menu",
        params={"exclude_allergen": ["dairy,mustard"]},
    )
    assert bad_resp.status_code == 400
    assert "mustard" in bad_resp.json()["detail"].lower()

    # Valid repeated/comma-separated codes filter accurately
    ok_resp = client.get(
        "/api/restaurants/RR01/menu",
        params={"exclude_allergen": ["PEANUT, dairy"]},
    )
    assert ok_resp.status_code == 200
    assert [d["id"] for d in ok_resp.json()["items"]] == ["DR001"]


@pytest.mark.db
def test_order_preview_locking_replay_and_user_scoped_queries(
    db_session: Session,
) -> None:
    _seed_repo_test_data(db_session)
    u_a = User(role="eval_user", is_eval_user=True, is_active=True)
    u_b = User(role="eval_user", is_eval_user=True, is_active=True)
    db_session.add_all([u_a, u_b])
    db_session.flush()
    db_session.add_all(
        [
            UserProfile(user_id=u_a.id, diet="veg", city="Bengaluru"),
            UserProfile(user_id=u_b.id, diet="veg", city="Bengaluru"),
        ]
    )
    raw_tok = generate_opaque_token()
    now_ts = datetime.now(UTC)
    tok_row = auth_repository.create_auth_token(
        db_session,
        user_id=u_a.id,
        token_hash=hash_token(raw_tok),
        token_scope="eval",
        created_at=now_ts,
        expires_at=now_ts + timedelta(hours=1),
    )
    db_session.commit()

    # Locking token lookup scoped to owner
    assert (
        auth_repository.get_token_by_id_and_user(
            db_session, tok_row.id, u_b.id, for_update=True
        )
        is None
    )
    assert (
        auth_repository.get_token_by_id_and_user(
            db_session, tok_row.id, u_a.id, for_update=True
        )
        is not None
    )

    # Cart + order + preview scoped queries & replay safety
    cart_service.add_item(db_session, u_a.id, dish_id="DR001", quantity=1)
    cart_service.add_item(db_session, u_a.id, dish_id="DR002", quantity=1)
    cart_view = cart_repository.get_active_cart_view(db_session, u_a.id)
    assert cart_view is not None
    _c, _r, view_items = cart_view
    assert len(view_items) == 2

    prev = order_service.create_preview(db_session, u_a.id, now=now_ts)
    assert (
        order_repository.get_preview_by_id_and_user(db_session, prev.preview_id, u_b.id)
        is None
    )

    # First atomic claim succeeds; second claim returns None
    tok_hash = hash_token(prev.confirmation_token)
    claimed = order_repository.claim_preview_atomically(
        db_session,
        preview_id=prev.preview_id,
        token_hash=tok_hash,
        user_id=u_a.id,
        now_ts=now_ts + timedelta(seconds=1),
    )
    assert claimed is not None
    assert (
        order_repository.claim_preview_atomically(
            db_session,
            preview_id=prev.preview_id,
            token_hash=tok_hash,
            user_id=u_a.id,
            now_ts=now_ts + timedelta(seconds=2),
        )
        is None
    )
    db_session.rollback()

    # Place normally and verify user-scoped detail query + deterministic item ordering
    order = order_service.place_order(
        db_session,
        u_a.id,
        preview_id=prev.preview_id,
        confirmation_token=prev.confirmation_token,
        now=now_ts + timedelta(seconds=3),
    )
    assert (
        order_repository.get_order_detail_by_id_and_user(db_session, order.id, u_b.id)
        is None
    )
    detail = order_repository.get_order_detail_by_id_and_user(
        db_session, order.id, u_a.id
    )
    assert detail is not None
    _ord, rest_name, ord_items = detail
    assert rest_name == "Repo Bistro"
    assert [it.dish_id for it in ord_items] == ["DR001", "DR002"]

    assert (
        order_repository.get_order_detail_by_id_and_user(db_session, uuid4(), u_a.id)
        is None
    )
