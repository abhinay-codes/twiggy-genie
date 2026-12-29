"""SQLAlchemy 2.x repository for `auth_tokens` persistence and verification."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.models.user import AuthToken, User


def create_auth_token(
    session: Session,
    *,
    user_id: UUID,
    token_hash: str,
    token_scope: str,
    created_at: datetime,
    expires_at: datetime,
    label: str | None = None,
) -> AuthToken:
    """Insert a hashed bearer token record (flushes without committing)."""
    token = AuthToken(
        user_id=user_id,
        token_hash=token_hash,
        token_scope=token_scope,
        label=label,
        created_at=created_at,
        expires_at=expires_at,
    )
    session.add(token)
    session.flush()
    return token


def get_token_with_user_by_hash(
    session: Session,
    token_hash: str,
) -> tuple[AuthToken, User] | None:
    """Fetch a token and its owning user in a single JOIN query (never trusts stale ORM cache)."""
    stmt = (
        select(AuthToken, User)
        .join(User, User.id == AuthToken.user_id)
        .where(AuthToken.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    token, user = row
    return token, user


def get_token_by_id_and_user(
    session: Session,
    token_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> AuthToken | None:
    """Fetch a specific token scoped to its owning user, optionally locked."""
    stmt = select(AuthToken).where(
        AuthToken.id == token_id,
        AuthToken.user_id == user_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return session.scalar(stmt)


def touch_token_last_used_atomically(
    session: Session,
    *,
    token_id: UUID,
    used_at: datetime,
    stale_before: datetime,
) -> datetime | None:
    """Atomically update `last_used_at` only if unrevoked, unexpired, and NULL or stale.

    Returns the persisted `last_used_at` timestamp if updated, or `None` if skipped
    (either another concurrent request already updated it inside the throttle window,
    or the token became revoked/expired). Never extends `expires_at`.
    """
    stmt = (
        update(AuthToken)
        .where(
            AuthToken.id == token_id,
            AuthToken.revoked_at.is_(None),
            AuthToken.expires_at > used_at,
            or_(
                AuthToken.last_used_at.is_(None),
                AuthToken.last_used_at <= stale_before,
            ),
        )
        .values(last_used_at=func.greatest(used_at, AuthToken.created_at))
        .returning(AuthToken.last_used_at)
    )
    updated_ts = session.scalar(stmt)
    if updated_ts is not None:
        session.flush()
    return updated_ts


def revoke_token(
    session: Session,
    token: AuthToken,
    revoked_at: datetime,
) -> AuthToken:
    """Mark a token revoked (flushes without committing)."""
    effective = revoked_at if revoked_at >= token.created_at else token.created_at
    token.revoked_at = effective
    session.flush()
    return token


def revoke_all_user_tokens_by_scope(
    session: Session,
    *,
    user_id: UUID,
    token_scope: str,
    revoked_at: datetime,
) -> int:
    """Atomically revoke all active tokens of `token_scope` owned strictly by `user_id`.

    Preserves existing `revoked_at` on already-revoked tokens and never affects
    other users or other token scopes. Flushes without committing.
    """
    stmt = (
        update(AuthToken)
        .where(
            AuthToken.user_id == user_id,
            AuthToken.token_scope == token_scope,
            AuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=func.greatest(revoked_at, AuthToken.created_at))
    )
    result = session.execute(stmt)
    session.flush()
    return int(result.rowcount or 0)


def revoke_other_user_tokens_by_scope(
    session: Session,
    *,
    user_id: UUID,
    token_scope: str,
    exclude_token_id: UUID,
    revoked_at: datetime,
) -> int:
    """Atomically revoke all active tokens of `token_scope` except `exclude_token_id`."""
    stmt = (
        update(AuthToken)
        .where(
            AuthToken.user_id == user_id,
            AuthToken.token_scope == token_scope,
            AuthToken.id != exclude_token_id,
            AuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=func.greatest(revoked_at, AuthToken.created_at))
    )
    result = session.execute(stmt)
    session.flush()
    return int(result.rowcount or 0)


def revoke_all_user_tokens(
    session: Session,
    *,
    user_id: UUID,
    revoked_at: datetime,
) -> int:
    """Atomically revoke ALL active tokens across every scope owned by `user_id`."""
    stmt = (
        update(AuthToken)
        .where(
            AuthToken.user_id == user_id,
            AuthToken.revoked_at.is_(None),
        )
        .values(revoked_at=func.greatest(revoked_at, AuthToken.created_at))
    )
    result = session.execute(stmt)
    session.flush()
    return int(result.rowcount or 0)
