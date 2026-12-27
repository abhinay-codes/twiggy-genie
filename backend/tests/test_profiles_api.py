"""Tests for User Profile APIs (`POST/GET/PUT /api/profiles`) with bearer auth."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import generate_opaque_token, hash_token
from app.main import create_app
from app.models import Allergen, User, UserProfile, UserProfileAllergen
from app.repositories import auth_repository, profile_repository
from app.schemas.profile import ProfileCreateRequest
from app.services import profile_service
from app.services.profile_service import (
    ProfileConflictError,
    ProfileNotFoundError,
    UnknownAllergenError,
)


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_allergens(db_session: Session) -> None:
    db_session.add_all(
        [
            Allergen(code="dairy", display_name="Dairy"),
            Allergen(code="egg", display_name="Egg"),
            Allergen(code="gluten", display_name="Gluten"),
            Allergen(code="peanut", display_name="Peanut"),
            Allergen(code="shellfish", display_name="Shellfish"),
            Allergen(code="soy", display_name="Soy"),
            Allergen(code="tree_nut", display_name="Tree Nut"),
        ]
    )
    db_session.commit()


def _auth_header_for_user(db_session: Session, user_id: str | UUID) -> dict[str, str]:
    uid = UUID(user_id) if isinstance(user_id, str) else user_id
    token = generate_opaque_token()
    now = datetime.now(UTC)
    auth_repository.create_auth_token(
        db_session,
        user_id=uid,
        token_hash=hash_token(token),
        token_scope="eval",
        created_at=now,
        expires_at=now + timedelta(hours=24),
    )
    db_session.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.db
def test_create_get_and_update_profile_lifecycle(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    # Create profile with email, unsorted/duplicate allergens, budget, and coords.
    create_resp = client.post(
        "/api/profiles",
        json={
            "email": "  Alice@Example.COM ",
            "diet": "jain",
            "allergens": ["Peanut", "dairy", "peanut"],
            "city": "  Bengaluru  ",
            "budget": 500,
            "delivery_address": "MG Road",
            "delivery_lat": 12.9716,
            "delivery_lng": 77.5946,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    user_id = created["user_id"]
    headers = _auth_header_for_user(db_session, user_id)

    assert created["email"] == "alice@example.com"
    assert created["diet"] == "jain"
    assert created["jain_required"] is True
    assert created["allergens"] == ["dairy", "peanut"]
    assert created["city"] == "Bengaluru"
    assert created["budget"] == 500.0
    assert type(created["budget"]) is float
    assert type(created["delivery_lat"]) is float
    assert type(created["delivery_lng"]) is float
    assert "password_hash" not in created
    assert "token_hash" not in created

    # GET retrieves the persisted profile when authenticated as owner.
    get_resp = client.get(f"/api/profiles/{user_id}", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["user_id"] == user_id
    assert get_resp.json()["allergens"] == ["dairy", "peanut"]

    # PUT updates diet, allergens (drops peanut, adds soy), city, and clears budget.
    update_resp = client.put(
        f"/api/profiles/{user_id}",
        headers=headers,
        json={
            "diet": "eggetarian",
            "allergens": ["soy", "dairy"],
            "city": "Mumbai",
            "budget": None,
            "delivery_address": None,
            "delivery_lat": None,
            "delivery_lng": None,
        },
    )
    assert update_resp.status_code == 200
    updated = update_resp.json()
    assert updated["user_id"] == user_id
    assert updated["email"] == "alice@example.com"  # email untouched by PUT
    assert updated["diet"] == "eggetarian"
    assert updated["jain_required"] is False
    assert updated["allergens"] == ["dairy", "soy"]
    assert updated["city"] == "Mumbai"
    assert updated["budget"] is None
    assert updated["delivery_lat"] is None
    assert updated["delivery_lng"] is None


@pytest.mark.db
@pytest.mark.parametrize(
    "diet,expected_jain",
    [("veg", False), ("jain", True), ("eggetarian", False), ("nonveg", False)],
)
def test_all_supported_diets_and_eval_user_without_email(
    db_session: Session, diet: str, expected_jain: bool
) -> None:
    client = _client_for_session(db_session)
    resp = client.post(
        "/api/profiles",
        json={"diet": diet, "allergens": [], "city": "Pune"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] is None
    assert body["diet"] == diet
    assert body["jain_required"] is expected_jain
    assert body["budget"] is None


@pytest.mark.db
def test_unknown_allergens_and_duplicate_email_handling(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    # Unknown allergen on POST fails with 400 and persists nothing.
    bad_post = client.post(
        "/api/profiles",
        json={
            "email": "bob@example.com",
            "diet": "veg",
            "allergens": ["dairy", "sesame"],
            "city": "Delhi",
        },
    )
    assert bad_post.status_code == 400
    assert "sesame" in bad_post.json()["detail"]
    assert db_session.scalar(select(func.count()).select_from(User)) == 0

    # Valid user creation.
    ok_post = client.post(
        "/api/profiles",
        json={"email": "bob@example.com", "diet": "veg", "allergens": ["dairy"], "city": "Delhi"},
    )
    assert ok_post.status_code == 201
    bob_id = ok_post.json()["user_id"]
    headers = _auth_header_for_user(db_session, bob_id)

    # Duplicate email (different casing) returns 409 and does NOT overwrite existing profile.
    dup = client.post(
        "/api/profiles",
        json={"email": "BOB@example.com", "diet": "nonveg", "allergens": [], "city": "Chennai"},
    )
    assert dup.status_code == 409
    still_bob = client.get(f"/api/profiles/{bob_id}", headers=headers)
    assert still_bob.json()["diet"] == "veg"
    assert still_bob.json()["city"] == "Delhi"

    # Unknown allergen on PUT returns 400 and preserves previous allergens.
    bad_put = client.put(
        f"/api/profiles/{bob_id}",
        headers=headers,
        json={"diet": "veg", "allergens": ["unknown_x"], "city": "Delhi"},
    )
    assert bad_put.status_code == 400
    assert client.get(f"/api/profiles/{bob_id}", headers=headers).json()["allergens"] == ["dairy"]


@pytest.mark.db
def test_validation_errors_and_privileged_field_rejection(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    for payload in (
        {"diet": "egg", "allergens": [], "city": "Pune"},
        {"diet": "veg", "allergens": [], "city": "   "},
        {"diet": "veg", "allergens": [], "city": "Pune", "budget": 0},
        {"diet": "veg", "allergens": [], "city": "Pune", "budget": -50},
        {"diet": "veg", "allergens": [], "city": "Pune", "delivery_lat": 18.5},
        {"diet": "veg", "allergens": [], "city": "Pune", "role": "admin"},
        {"diet": "veg", "allergens": [], "city": "Pune", "password_hash": "fake"},
        {"diet": "veg", "allergens": [], "city": "Pune", "user_id": str(uuid4())},
        {"diet": "veg", "allergens": [], "city": "Pune", "email": "not-an-email"},
    ):
        resp = client.post("/api/profiles", json=payload)
        assert resp.status_code == 422, f"Expected 422 for {payload}, got {resp.status_code}"

    # Blank allergen string returns 400 from service validation.
    blank_allergen = client.post(
        "/api/profiles",
        json={"diet": "veg", "allergens": ["   "], "city": "Pune"},
    )
    assert blank_allergen.status_code == 400


@pytest.mark.db
def test_missing_and_inactive_users_return_401_or_403(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    # Unauthenticated requests fail with 401.
    missing_id = uuid4()
    assert client.get(f"/api/profiles/{missing_id}").status_code == 401
    assert (
        client.put(
            f"/api/profiles/{missing_id}",
            json={"diet": "veg", "allergens": [], "city": "Pune"},
        ).status_code
        == 401
    )

    # Authenticated caller targeting a different (even non-existent) UUID gets 403 (no existence leak).
    created = client.post(
        "/api/profiles",
        json={"diet": "veg", "allergens": [], "city": "Pune"},
    )
    uid = created.json()["user_id"]
    headers = _auth_header_for_user(db_session, uid)
    assert client.get(f"/api/profiles/{missing_id}", headers=headers).status_code == 403
    assert client.get("/api/profiles/not-a-uuid", headers=headers).status_code == 422

    # Soft-deactivated user token is rejected with 401.
    user = db_session.get(User, UUID(uid))
    assert user is not None
    user.is_active = False
    db_session.flush()

    assert client.get(f"/api/profiles/{uid}", headers=headers).status_code == 401
    assert (
        client.put(
            f"/api/profiles/{uid}",
            headers=headers,
            json={"diet": "nonveg", "allergens": [], "city": "Mumbai"},
        ).status_code
        == 401
    )


@pytest.mark.db
def test_transaction_rollback_on_multi_table_creation_failure(db_session: Session) -> None:
    _seed_allergens(db_session)

    real_fn = profile_repository.create_eval_user_with_profile

    def _failing_create(session: Session, **kwargs):
        real_fn(session, **kwargs)
        raise RuntimeError("Simulated failure after inserting User and UserProfile.")

    payload = ProfileCreateRequest(
        email="rollback@example.com",
        diet="veg",
        allergens=["dairy"],
        city="Hyderabad",
        budget=350.0,
    )
    with patch.object(
        profile_repository, "create_eval_user_with_profile", side_effect=_failing_create
    ):
        with pytest.raises(RuntimeError, match="Simulated failure"):
            profile_service.create_profile(db_session, payload)

    assert db_session.scalar(select(func.count()).select_from(User)) == 0
    assert db_session.scalar(select(func.count()).select_from(UserProfile)) == 0
    assert db_session.scalar(select(func.count()).select_from(UserProfileAllergen)) == 0


@pytest.mark.db
def test_service_raises_domain_exceptions_without_http_coupling(db_session: Session) -> None:
    _seed_allergens(db_session)
    missing_id = uuid4()
    with pytest.raises(ProfileNotFoundError):
        profile_service.get_profile(db_session, missing_id, actor_user_id=missing_id)
    with pytest.raises(UnknownAllergenError):
        profile_service.create_profile(
            db_session,
            ProfileCreateRequest(diet="veg", allergens=["mustard"], city="Pune"),
        )
    profile_service.create_profile(
        db_session,
        ProfileCreateRequest(email="dup@example.com", diet="veg", allergens=[], city="Pune"),
    )
    with pytest.raises(ProfileConflictError):
        profile_service.create_profile(
            db_session,
            ProfileCreateRequest(email="dup@example.com", diet="nonveg", allergens=[], city="Delhi"),
        )
