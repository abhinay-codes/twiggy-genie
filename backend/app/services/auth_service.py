"""Shared authentication and opaque bearer-token service (HTTP-agnostic)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.security import (
    EVAL_TOKEN_TTL,
    generate_opaque_token,
    hash_token,
    verify_token_hash,
)
from app.core.utils import to_utc
from app.repositories import auth_repository
from app.schemas.auth import AuthenticatedUser, EvalTokenRequest, EvalTokenResponse, TokenRevokeResponse
from app.services import profile_service
from app.services.profile_service import ProfileConflictError

_GENERIC_AUTH_ERROR = "Invalid or expired authentication token."
TOKEN_LAST_USED_THROTTLE = timedelta(minutes=5)


class AuthenticationError(DomainError, PermissionError):
    """Raised when a bearer token is missing, invalid, expired, revoked, or belongs to an inactive user."""

    default_code = "AUTHENTICATION_FAILED"


def issue_eval_token(
    session: Session,
    payload: EvalTokenRequest,
    *,
    now: datetime | None = None,
) -> EvalTokenResponse:
    """Atomically provision an eval user/profile and issue a 24-hour opaque bearer token.

    Returns the plaintext token once; persists only its SHA-256 hex hash.
    """
    issued_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    expires_at = issued_at + EVAL_TOKEN_TTL

    plaintext_token = generate_opaque_token()
    token_hash = hash_token(plaintext_token)

    try:
        user, _profile, _allergens = profile_service.provision_eval_user_profile(
            session,
            diet=payload.diet,
            allergens=payload.allergens,
            city=payload.city,
            budget=payload.budget,
            delivery_address=payload.delivery_address,
            delivery_lat=payload.delivery_lat,
            delivery_lng=payload.delivery_lng,
        )
        auth_repository.create_auth_token(
            session,
            user_id=user.id,
            token_hash=token_hash,
            token_scope="eval",
            created_at=issued_at,
            expires_at=expires_at,
            label="eval_token",
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ProfileConflictError("Could not provision evaluation user or token.") from exc
    except Exception:
        session.rollback()
        raise

    return EvalTokenResponse(
        access_token=plaintext_token,
        token_type="bearer",
        user_id=user.id,
        token_scope="eval",
        expires_at=expires_at,
    )


def authenticate_bearer_token(
    session: Session,
    plaintext_token: str,
    *,
    now: datetime | None = None,
    commit_on_touch: bool = True,
) -> AuthenticatedUser:
    """Verify an opaque bearer token and return the authenticated caller identity.

    Security & transaction behavior:
    - Always queries the database fresh (`populate_existing=True`) and validates
      hash, `revoked_at`, `expires_at`, and `user.is_active` on every request.
    - Never caches authentication results and never extends `expires_at`.
    - Throttles `last_used_at` writes to once per `TOKEN_LAST_USED_THROTTLE` (5 min):
      - When `last_used_at` is fresh, performs ZERO writes, flushes, or commits.
      - When NULL or >= 5 min stale, executes an atomic conditional `UPDATE` checking
        `revoked_at IS NULL AND expires_at > used_at`. If 0 rows are updated, re-reads
        fresh DB state and rejects if revoked/expired/inactive.
      - Commits the `last_used_at` update ONLY when `commit_on_touch=True` AND the
        caller session has no unrelated pending ORM work (`new`/`dirty`/`deleted`);
        otherwise runs the update inside a savepoint (`begin_nested()`).
    """
    if not plaintext_token or not plaintext_token.strip():
        raise AuthenticationError(_GENERIC_AUTH_ERROR)

    check_time = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    candidate_hash = hash_token(plaintext_token)

    result = auth_repository.get_token_with_user_by_hash(session, candidate_hash)
    if result is None:
        raise AuthenticationError(_GENERIC_AUTH_ERROR)

    token, user = result
    if not verify_token_hash(plaintext_token, token.token_hash):
        raise AuthenticationError(_GENERIC_AUTH_ERROR)
    if token.revoked_at is not None:
        raise AuthenticationError(_GENERIC_AUTH_ERROR, code="TOKEN_REVOKED")
    if to_utc(token.expires_at) <= check_time:
        raise AuthenticationError(_GENERIC_AUTH_ERROR, code="TOKEN_EXPIRED")
    if not user.is_active:
        raise AuthenticationError(
            _GENERIC_AUTH_ERROR,
            code="AUTHENTICATION_FAILED",
            details={"reason": "inactive_user"},
        )

    last_used = to_utc(token.last_used_at)
    should_touch = (
        last_used is None or (check_time - last_used) >= TOKEN_LAST_USED_THROTTLE
    )
    if should_touch:
        stale_before = check_time - TOKEN_LAST_USED_THROTTLE
        has_caller_pending_work = bool(
            session.new or session.dirty or session.deleted
        )
        should_commit = commit_on_touch and not has_caller_pending_work
        if should_commit:
            try:
                updated_ts = auth_repository.touch_token_last_used_atomically(
                    session,
                    token_id=token.id,
                    used_at=check_time,
                    stale_before=stale_before,
                )
                session.commit()
            except Exception:
                session.rollback()
                raise
        else:
            with session.begin_nested():
                updated_ts = auth_repository.touch_token_last_used_atomically(
                    session,
                    token_id=token.id,
                    used_at=check_time,
                    stale_before=stale_before,
                )

        if updated_ts is None:
            refreshed = auth_repository.get_token_with_user_by_hash(
                session, candidate_hash
            )
            if refreshed is None:
                raise AuthenticationError(_GENERIC_AUTH_ERROR)
            r_token, r_user = refreshed
            if r_token.revoked_at is not None:
                raise AuthenticationError(_GENERIC_AUTH_ERROR, code="TOKEN_REVOKED")
            if to_utc(r_token.expires_at) <= check_time:
                raise AuthenticationError(_GENERIC_AUTH_ERROR, code="TOKEN_EXPIRED")
            if not r_user.is_active:
                raise AuthenticationError(
                    _GENERIC_AUTH_ERROR,
                    code="AUTHENTICATION_FAILED",
                    details={"reason": "inactive_user"},
                )

    return AuthenticatedUser(
        user_id=user.id,
        token_id=token.id,
        role=user.role,
        is_eval_user=user.is_eval_user,
        token_scope=token.token_scope,
        expires_at=to_utc(token.expires_at),
    )


def revoke_current_token(
    session: Session,
    auth_user: AuthenticatedUser,
    *,
    now: datetime | None = None,
) -> TokenRevokeResponse:
    """Revoke the caller's active bearer token."""
    revoked_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)

    try:
        token = auth_repository.get_token_by_id_and_user(
            session, auth_user.token_id, auth_user.user_id, for_update=True
        )
        if token is None or token.revoked_at is not None:
            raise AuthenticationError(
                _GENERIC_AUTH_ERROR,
                code="TOKEN_REVOKED" if token is not None else "AUTHENTICATION_FAILED",
            )
        updated = auth_repository.revoke_token(session, token, revoked_at)
        session.commit()
    except Exception:
        session.rollback()
        raise

    assert updated.revoked_at is not None
    return TokenRevokeResponse(
        status="revoked",
        token_id=updated.id,
        revoked_at=to_utc(updated.revoked_at),
    )
