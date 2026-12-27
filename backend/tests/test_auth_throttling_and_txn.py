"""Tests for Phase 4.4.5 bearer-token `last_used_at` throttling, transactions & concurrency."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.core.database import create_session_factory
from app.models import AuthToken, User, UserProfile
from app.repositories import auth_repository
from app.schemas.auth import EvalTokenRequest
from app.services import auth_service
from app.services.auth_service import TOKEN_LAST_USED_THROTTLE, AuthenticationError


@pytest.mark.db
def test_last_used_at_throttling_and_no_commit_when_fresh(
    db_session: Session,
) -> None:
    assert TOKEN_LAST_USED_THROTTLE == timedelta(minutes=5)
    t0 = datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)
    issued = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
        now=t0,
    )
    tok_row = db_session.scalar(
        select(AuthToken).where(AuthToken.user_id == issued.user_id)
    )
    assert tok_row is not None
    assert tok_row.last_used_at is None
    original_expires = tok_row.expires_at

    # 1. NULL last_used_at -> updates immediately
    auth_service.authenticate_bearer_token(
        db_session, issued.access_token, now=t0 + timedelta(seconds=10)
    )
    db_session.refresh(tok_row)
    first_used = tok_row.last_used_at
    assert first_used == t0 + timedelta(seconds=10)
    assert tok_row.expires_at == original_expires

    # 2. Inside 5-min window (multiple requests) -> NO write, NO flush, NO commit
    with (
        patch.object(
            auth_repository,
            "touch_token_last_used_atomically",
            side_effect=AssertionError("Should not touch inside throttle window"),
        ),
        patch.object(
            db_session,
            "commit",
            side_effect=AssertionError("Read-only auth should not commit"),
        ),
    ):
        for offset in (30, 120, 299):
            au = auth_service.authenticate_bearer_token(
                db_session,
                issued.access_token,
                now=first_used + timedelta(seconds=offset),
            )
            assert au.user_id == issued.user_id

    db_session.refresh(tok_row)
    assert tok_row.last_used_at == first_used

    # 3. Exactly at 5-minute threshold -> updates
    at_threshold = first_used + TOKEN_LAST_USED_THROTTLE
    auth_service.authenticate_bearer_token(
        db_session, issued.access_token, now=at_threshold
    )
    db_session.refresh(tok_row)
    assert tok_row.last_used_at == at_threshold
    assert tok_row.expires_at == original_expires

    # 4. Older than 5 minutes -> updates again
    older_time = at_threshold + timedelta(minutes=8)
    auth_service.authenticate_bearer_token(
        db_session, issued.access_token, now=older_time
    )
    db_session.refresh(tok_row)
    assert tok_row.last_used_at == older_time
    assert tok_row.expires_at == original_expires


@pytest.mark.db
def test_throttled_update_preserves_caller_pending_work_and_stale_orm_guard(
    db_session: Session,
) -> None:
    t0 = datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)
    issued = auth_service.issue_eval_token(
        db_session,
        EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
        now=t0,
    )
    # Stage unrelated pending ORM work in caller session
    pending_user = User(role="eval_user", is_eval_user=True, is_active=True)
    db_session.add(pending_user)
    assert pending_user in db_session.new

    with patch.object(
        db_session,
        "commit",
        side_effect=AssertionError("Must not commit caller's unrelated pending work"),
    ):
        au = auth_service.authenticate_bearer_token(
            db_session, issued.access_token, now=t0 + timedelta(seconds=5)
        )
        assert au.user_id == issued.user_id

    # `session.begin_nested()` flushes pending ORM work into the caller's uncommitted
    # transaction without committing it; rolling back the caller session discards it.
    pending_id = pending_user.id
    assert pending_id is not None
    db_session.rollback()
    assert db_session.get(User, pending_id) is None

    # Conditional update returning None because token got revoked mid-flight -> TOKEN_REVOKED
    tok_row = db_session.scalar(
        select(AuthToken).where(AuthToken.user_id == issued.user_id)
    )
    assert tok_row is not None
    tok_row.last_used_at = t0  # force stale so touch runs
    db_session.commit()

    def _revoke_during_touch(session: Session, *, token_id, used_at, stale_before):
        auth_repository.revoke_token(session, tok_row, used_at)
        return None

    with (
        patch.object(
            auth_repository,
            "touch_token_last_used_atomically",
            side_effect=_revoke_during_touch,
        ),
        pytest.raises(AuthenticationError) as exc_info,
    ):
        auth_service.authenticate_bearer_token(
            db_session, issued.access_token, now=t0 + timedelta(minutes=10)
        )
    assert exc_info.value.code == "TOKEN_REVOKED"


@pytest.mark.db
def test_concurrent_auth_and_revocation_and_no_stale_orm_auth(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    user_id = None

    with session_factory() as setup:
        issued = auth_service.issue_eval_token(
            setup,
            EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
        )
        user_id = issued.user_id

    try:
        # 1. Pre-load token into a reused session (simulate stale ORM identity map)
        with session_factory() as reused_session:
            first_au = auth_service.authenticate_bearer_token(
                reused_session, issued.access_token
            )
            assert first_au.user_id == user_id

            # Revoke from a DIFFERENT PostgreSQL session
            with session_factory() as revoke_session:
                auth_service.revoke_current_token(revoke_session, first_au)

            # Reused session with stale cached AuthToken MUST STILL reject immediately!
            with pytest.raises(AuthenticationError) as exc_info:
                auth_service.authenticate_bearer_token(
                    reused_session, issued.access_token
                )
            assert exc_info.value.code == "TOKEN_REVOKED"

        # 2. Fresh token: concurrent authenticate vs revoke race on real PostgreSQL
        with session_factory() as setup:
            issued2 = auth_service.issue_eval_token(
                setup,
                EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=500),
            )
            user_id_2 = issued2.user_id
        try:
            barrier = threading.Barrier(2)
            auth_outcome: list[str] = []
            lock = threading.Lock()

            def auth_worker() -> None:
                with session_factory() as ws:
                    barrier.wait(timeout=5)
                    try:
                        auth_service.authenticate_bearer_token(ws, issued2.access_token)
                        res = "ok"
                    except AuthenticationError as exc:
                        res = exc.code
                    with lock:
                        auth_outcome.append(res)

            def revoke_worker() -> None:
                with session_factory() as ws:
                    au_tmp = auth_service.authenticate_bearer_token(
                        ws, issued2.access_token
                    )
                    barrier.wait(timeout=5)
                    auth_service.revoke_current_token(ws, au_tmp)

            t1 = threading.Thread(target=auth_worker)
            t2 = threading.Thread(target=revoke_worker)
            t1.start()
            t2.start()
            t1.join(timeout=10)
            t2.join(timeout=10)

            assert auth_outcome[0] in ("ok", "TOKEN_REVOKED")
            # Post-revocation authentication MUST ALWAYS fail with TOKEN_REVOKED
            with session_factory() as verify:
                with pytest.raises(AuthenticationError) as exc_info:
                    auth_service.authenticate_bearer_token(
                        verify, issued2.access_token
                    )
                assert exc_info.value.code == "TOKEN_REVOKED"
        finally:
            with session_factory() as cleanup2:
                cleanup2.execute(
                    delete(AuthToken).where(AuthToken.user_id == user_id_2)
                )
                cleanup2.execute(
                    delete(UserProfile).where(UserProfile.user_id == user_id_2)
                )
                cleanup2.execute(delete(User).where(User.id == user_id_2))
                cleanup2.commit()
    finally:
        if user_id is not None:
            with session_factory() as cleanup:
                cleanup.execute(delete(AuthToken).where(AuthToken.user_id == user_id))
                cleanup.execute(
                    delete(UserProfile).where(UserProfile.user_id == user_id)
                )
                cleanup.execute(delete(User).where(User.id == user_id))
                cleanup.commit()
