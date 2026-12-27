"""Tests for Phase 3.4 authentication, `/api/eval/token`, revocation, and profile authorization."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import EVAL_TOKEN_TTL, hash_token
from app.main import create_app
from app.models import Allergen, AuthToken, User, UserProfile, UserProfileAllergen
from app.repositories import auth_repository
from app.schemas.auth import EvalTokenRequest
from app.services import auth_service
from app.services.auth_service import AuthenticationError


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
    db_session.flush()


def _issue_eval(client: TestClient, **overrides) -> dict:
    payload = {
        "diet": "veg",
        "allergens": ["peanut", "dairy"],
        "city": "Bengaluru",
        "budget": 500,
    }
    payload.update(overrides)
    resp = client.post("/api/eval/token", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.db
def test_issue_eval_token_hashes_only_and_sets_24h_expiry(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    before = datetime.now(UTC)
    issued = _issue_eval(client)
    after = datetime.now(UTC)

    plaintext = issued["access_token"]
    user_id = UUID(issued["user_id"])
    assert issued["token_type"] == "bearer"
    assert issued["token_scope"] == "eval"
    assert "token_hash" not in issued
    assert "password_hash" not in issued

    # Verify DB stores ONLY the SHA-256 hash, never plaintext.
    token_row = db_session.scalar(select(AuthToken).where(AuthToken.user_id == user_id))
    assert token_row is not None
    assert token_row.token_hash != plaintext
    assert token_row.token_hash == hash_token(plaintext)
    assert token_row.token_scope == "eval"
    assert token_row.revoked_at is None

    # Verify eval user flags.
    user_row = db_session.get(User, user_id)
    assert user_row is not None
    assert user_row.is_eval_user is True
    assert user_row.role == "eval_user"
    assert user_row.password_hash is None

    # Verify expiry is ~24 hours (NOT 7 days).
    expires_at = datetime.fromisoformat(issued["expires_at"])
    assert expires_at.tzinfo is not None
    assert before + EVAL_TOKEN_TTL - timedelta(seconds=5) <= expires_at <= after + EVAL_TOKEN_TTL + timedelta(seconds=5)

    # Returned token authenticates caller's own profile read.
    me = client.get(
        f"/api/profiles/{user_id}",
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert me.status_code == 200
    assert me.json()["diet"] == "veg"
    assert me.json()["allergens"] == ["dairy", "peanut"]
    assert me.json()["budget"] == 500.0

    # Using the token must NOT extend expires_at.
    db_session.refresh(token_row)
    assert token_row.expires_at == expires_at


@pytest.mark.db
def test_repeated_eval_token_issuance_returns_distinct_tokens(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    t1 = _issue_eval(client)
    t2 = _issue_eval(client)
    assert t1["access_token"] != t2["access_token"]
    assert t1["user_id"] != t2["user_id"]


@pytest.mark.db
def test_issue_eval_token_validation_errors(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    for bad_body in (
        {"diet": "egg", "allergens": [], "city": "Bengaluru"},
        {"diet": "veg", "allergens": [], "city": "   "},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 0},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": -100},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "role": "admin"},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "token_scope": "mcp"},
    ):
        resp = client.post("/api/eval/token", json=bad_body)
        assert resp.status_code == 422, f"Expected 422 for {bad_body}, got {resp.status_code}"

    unknown_alg = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["sesame"], "city": "Bengaluru"},
    )
    assert unknown_alg.status_code == 400
    assert "sesame" in unknown_alg.json()["detail"]
    assert db_session.scalar(select(func.count()).select_from(User)) == 0
    assert db_session.scalar(select(func.count()).select_from(AuthToken)) == 0


@pytest.mark.db
def test_issue_eval_token_rolls_back_on_token_persistence_failure(db_session: Session) -> None:
    _seed_allergens(db_session)
    payload = EvalTokenRequest(diet="veg", allergens=["dairy"], city="Pune", budget=300)

    with patch.object(
        auth_repository, "create_auth_token", side_effect=RuntimeError("DB insert failed")
    ):
        with pytest.raises(RuntimeError, match="DB insert failed"):
            auth_service.issue_eval_token(db_session, payload)

    assert db_session.scalar(select(func.count()).select_from(User)) == 0
    assert db_session.scalar(select(func.count()).select_from(UserProfile)) == 0
    assert db_session.scalar(select(func.count()).select_from(UserProfileAllergen)) == 0
    assert db_session.scalar(select(func.count()).select_from(AuthToken)) == 0


@pytest.mark.db
def test_bearer_authentication_rejects_missing_malformed_invalid_expired_revoked_and_inactive(
    db_session: Session,
) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    issued = _issue_eval(client)
    uid = UUID(issued["user_id"])
    token = issued["access_token"]

    # Missing header.
    r_missing = client.get(f"/api/profiles/{uid}")
    assert r_missing.status_code == 401
    assert r_missing.headers.get("WWW-Authenticate") == "Bearer"

    # Malformed headers.
    for bad_header in ("Basic abc", "Bearer", "Bearer a b", "Token " + token, "Bearer   "):
        r_bad = client.get(f"/api/profiles/{uid}", headers={"Authorization": bad_header})
        assert r_bad.status_code == 401, f"Expected 401 for {bad_header!r}"
        assert r_bad.headers.get("WWW-Authenticate") == "Bearer"

    # Unknown / invalid token.
    r_invalid = client.get(
        f"/api/profiles/{uid}", headers={"Authorization": "Bearer totally-invalid-token"}
    )
    assert r_invalid.status_code == 401
    assert r_invalid.headers.get("WWW-Authenticate") == "Bearer"

    # Expired token (verified at service time +25h).
    with pytest.raises(AuthenticationError):
        auth_service.authenticate_bearer_token(
            db_session, token, now=datetime.now(UTC) + timedelta(hours=25)
        )

    # Inactive user rejected with 401.
    user_row = db_session.get(User, uid)
    assert user_row is not None
    user_row.is_active = False
    db_session.flush()
    r_inactive = client.get(f"/api/profiles/{uid}", headers={"Authorization": f"Bearer {token}"})
    assert r_inactive.status_code == 401
    user_row.is_active = True
    db_session.flush()

    # Revocation invalidates token immediately.
    revoke_resp = client.post("/api/auth/revoke", headers={"Authorization": f"Bearer {token}"})
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["status"] == "revoked"
    r_revoked = client.get(f"/api/profiles/{uid}", headers={"Authorization": f"Bearer {token}"})
    assert r_revoked.status_code == 401


@pytest.mark.db
def test_profile_authorization_enforces_strict_ownership(db_session: Session) -> None:
    _seed_allergens(db_session)
    client = _client_for_session(db_session)

    user_a = _issue_eval(client, diet="veg", allergens=["peanut"], city="Bengaluru")
    user_b = _issue_eval(client, diet="jain", allergens=["dairy"], city="Mumbai")
    hdr_a = {"Authorization": f"Bearer {user_a['access_token']}"}
    hdr_b = {"Authorization": f"Bearer {user_b['access_token']}"}

    # Owner can GET and PUT their own profile.
    assert client.get(f"/api/profiles/{user_a['user_id']}", headers=hdr_a).status_code == 200
    upd_a = client.put(
        f"/api/profiles/{user_a['user_id']}",
        headers=hdr_a,
        json={"diet": "eggetarian", "allergens": ["soy"], "city": "Pune", "budget": 450},
    )
    assert upd_a.status_code == 200
    assert upd_a.json()["diet"] == "eggetarian"
    assert upd_a.json()["allergens"] == ["soy"]

    # User A CANNOT read or update User B's profile (403 Forbidden).
    assert client.get(f"/api/profiles/{user_b['user_id']}", headers=hdr_a).status_code == 403
    assert (
        client.put(
            f"/api/profiles/{user_b['user_id']}",
            headers=hdr_a,
            json={"diet": "nonveg", "allergens": [], "city": "Delhi"},
        ).status_code
        == 403
    )

    # Confirm User B's profile was untouched.
    check_b = client.get(f"/api/profiles/{user_b['user_id']}", headers=hdr_b)
    assert check_b.status_code == 200
    assert check_b.json()["diet"] == "jain"
    assert check_b.json()["city"] == "Mumbai"
