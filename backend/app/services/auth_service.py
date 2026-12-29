"""Shared authentication and opaque bearer-token service (HTTP-agnostic)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.security import (
    ALLOWED_TOKEN_SCOPES,
    API_TOKEN_TTL,
    EPHEMERAL_MCP_TOKEN_TTL,
    EVAL_TOKEN_TTL,
    generate_opaque_token,
    hash_password,
    hash_token,
    verify_password,
    verify_token_hash,
)
from app.core.utils import normalize_optional_text, to_utc
from app.models.agent import AgentConversation, AgentPendingPreview
from app.models.user import User, UserProfile, UserProfileAllergen
from app.repositories import auth_repository, profile_repository
from app.schemas.auth import (
    AuthenticatedUser,
    AuthTokenResponse,
    ChangePasswordRequest,
    ChangePasswordResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    LogoutAllResponse,
    RegisterRequest,
    TokenRevokeResponse,
)
from app.services import profile_service
from app.services.profile_service import (
    ALLOWED_DIETS,
    ProfileConflictError,
    _normalize_allergens,
    _normalize_budget,
    _normalize_coord,
    _validate_allergens_exist,
)

_GENERIC_AUTH_ERROR = "Invalid or expired authentication token."
_GENERIC_LOGIN_ERROR = "Invalid email or password."
TOKEN_LAST_USED_THROTTLE = timedelta(minutes=5)


class AuthenticationError(DomainError, PermissionError):
    """Raised when a bearer token or login credential is missing, invalid, expired, revoked, or inactive."""

    default_code = "AUTHENTICATION_FAILED"


class InsufficientScopeError(DomainError, PermissionError):
    """Raised when a valid bearer token lacks the scope required for an endpoint."""

    default_code = "INSUFFICIENT_SCOPE"


class AccountConflictError(DomainError, ValueError):
    """Raised when registering an account conflicts with an existing email."""

    default_code = "ACCOUNT_CONFLICT"


class AccountNotFoundError(DomainError, LookupError):
    """Raised when an internal account-lifecycle operation targets a missing user."""

    default_code = "USER_NOT_FOUND"


def enforce_token_scope(
    auth_user: AuthenticatedUser,
    allowed_scopes: frozenset[str],
) -> None:
    """Enforce least-privilege `token_scope` membership for an authenticated caller."""
    scope = auth_user.token_scope
    if (
        not isinstance(scope, str)
        or scope not in ALLOWED_TOKEN_SCOPES
        or scope not in allowed_scopes
    ):
        raise InsufficientScopeError("Insufficient token scope for this endpoint.")


def register_user(
    session: Session,
    payload: RegisterRequest,
    *,
    now: datetime | None = None,
) -> AuthTokenResponse:
    """Atomically register a customer account (Argon2id hash), profile, and initial `api` token."""
    issued_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    expires_at = issued_at + API_TOKEN_TTL

    email = payload.email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("Invalid email address.")
    if payload.diet not in ALLOWED_DIETS:
        raise ValueError(f"Unsupported diet value: {payload.diet!r}.")
    city = payload.city.strip()
    if not city:
        raise ValueError("city must not be blank.")

    allergen_codes = _normalize_allergens(payload.allergens)
    norm_budget = _normalize_budget(payload.budget)
    lat = _normalize_coord(payload.delivery_lat, name="delivery_lat", low=-90.0, high=90.0)
    lng = _normalize_coord(payload.delivery_lng, name="delivery_lng", low=-180.0, high=180.0)
    if (lat is None) != (lng is None):
        raise ValueError("delivery_lat and delivery_lng must both be provided or both omitted.")
    address = normalize_optional_text(payload.delivery_address)

    # Hash password before opening DB write work (validates length/null-byte rules).
    password_hash = hash_password(payload.password)
    plaintext_token = generate_opaque_token()
    token_hash = hash_token(plaintext_token)

    try:
        _validate_allergens_exist(session, allergen_codes)

        if profile_repository.get_user_by_email(session, email) is not None:
            raise AccountConflictError("Unable to register account with the provided email.")

        user, _profile = profile_repository.create_registered_user_with_profile(
            session,
            email=email,
            password_hash=password_hash,
            diet=payload.diet,
            city=city,
            budget=norm_budget,
            delivery_address=address,
            delivery_lat=lat,
            delivery_lng=lng,
            allergen_codes=allergen_codes,
        )
        auth_repository.create_auth_token(
            session,
            user_id=user.id,
            token_hash=token_hash,
            token_scope="api",
            created_at=issued_at,
            expires_at=expires_at,
            label="api_register",
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise AccountConflictError(
            "Unable to register account with the provided email."
        ) from exc
    except Exception:
        session.rollback()
        raise

    return AuthTokenResponse(
        access_token=plaintext_token,
        token_type="bearer",
        user_id=user.id,
        token_scope="api",
        expires_at=expires_at,
    )


def login_user(
    session: Session,
    payload: LoginRequest,
    *,
    now: datetime | None = None,
) -> AuthTokenResponse:
    """Authenticate an email/password account via Argon2id and issue an `api`-scoped token."""
    issued_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    expires_at = issued_at + API_TOKEN_TTL

    email = payload.email.strip().lower()
    user = profile_repository.get_user_by_email(session, email)

    # Always run Argon2id verification to equalize work across unknown vs. known emails.
    stored_hash = user.password_hash if user is not None else None
    password_ok = verify_password(payload.password, stored_hash)

    if (
        user is None
        or user.is_eval_user
        or not password_ok
        or not user.is_active
    ):
        raise AuthenticationError(_GENERIC_LOGIN_ERROR)

    plaintext_token = generate_opaque_token()
    token_hash = hash_token(plaintext_token)
    try:
        auth_repository.create_auth_token(
            session,
            user_id=user.id,
            token_hash=token_hash,
            token_scope="api",
            created_at=issued_at,
            expires_at=expires_at,
            label="api_login",
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    return AuthTokenResponse(
        access_token=plaintext_token,
        token_type="bearer",
        user_id=user.id,
        token_scope="api",
        expires_at=expires_at,
    )


def issue_ephemeral_mcp_token(
    session: Session,
    auth_user: AuthenticatedUser,
    *,
    now: datetime | None = None,
) -> tuple[UUID, str]:
    """Mint a short-lived internal `mcp`-scoped delegation token for one `/api/chat` turn.

    Allows registered customers (`api` tokens) to invoke LangGraph/MCP without
    broadening direct `/mcp` access to accept `api`-scoped tokens.
    """
    issued_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    expires_at = issued_at + EPHEMERAL_MCP_TOKEN_TTL
    plaintext_token = generate_opaque_token()
    token_hash = hash_token(plaintext_token)
    try:
        token = auth_repository.create_auth_token(
            session,
            user_id=auth_user.user_id,
            token_hash=token_hash,
            token_scope="mcp",
            created_at=issued_at,
            expires_at=expires_at,
            label="chat_ephemeral_mcp",
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return token.id, plaintext_token


def revoke_token_by_id(
    session: Session,
    *,
    token_id: UUID,
    user_id: UUID,
    now: datetime | None = None,
) -> bool:
    """Best-effort revoke a specific token owned by `user_id` (used for ephemeral cleanup)."""
    revoked_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    try:
        token = auth_repository.get_token_by_id_and_user(
            session, token_id, user_id, for_update=True
        )
        if token is None or token.revoked_at is not None:
            return False
        auth_repository.revoke_token(session, token, revoked_at)
        session.commit()
        return True
    except Exception:
        session.rollback()
        raise


def revoke_all_api_tokens(
    session: Session,
    auth_user: AuthenticatedUser,
    *,
    now: datetime | None = None,
) -> LogoutAllResponse:
    """Atomically revoke all active `api`-scoped tokens belonging to `auth_user.user_id`."""
    enforce_token_scope(auth_user, frozenset({"api"}))
    revoked_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    try:
        count = auth_repository.revoke_all_user_tokens_by_scope(
            session,
            user_id=auth_user.user_id,
            token_scope="api",
            revoked_at=revoked_at,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return LogoutAllResponse(status="revoked", revoked_count=count)


def change_password(
    session: Session,
    auth_user: AuthenticatedUser,
    payload: ChangePasswordRequest,
    *,
    now: datetime | None = None,
) -> ChangePasswordResponse:
    """Atomically verify current password, update Argon2id hash, and revoke other `api` tokens.

    Keeps the caller's current `api` token active so their current session continues
    without forced re-login while invalidating all other active `api` sessions.
    """
    enforce_token_scope(auth_user, frozenset({"api"}))
    changed_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)

    user = session.scalar(
        select(User).where(User.id == auth_user.user_id).with_for_update()
    )
    if user is None or not user.is_active or user.is_eval_user:
        raise AuthenticationError(_GENERIC_AUTH_ERROR)

    if not verify_password(payload.current_password, user.password_hash):
        raise AuthenticationError(
            "Current password is incorrect.",
            code="INVALID_CURRENT_PASSWORD",
        )

    if payload.new_password == payload.current_password:
        raise ValueError("New password must differ from current password.")

    new_hash = hash_password(payload.new_password)
    try:
        user.password_hash = new_hash
        user.updated_at = max(changed_at, to_utc(user.created_at))
        session.flush()
        revoked_other = auth_repository.revoke_other_user_tokens_by_scope(
            session,
            user_id=user.id,
            token_scope="api",
            exclude_token_id=auth_user.token_id,
            revoked_at=changed_at,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    return ChangePasswordResponse(
        status="password_changed",
        revoked_other_tokens=revoked_other,
    )


def internal_disable_user(
    session: Session,
    *,
    user_id: UUID,
    now: datetime | None = None,
) -> int:
    """INTERNAL ONLY: Deactivate a user and revoke all active tokens across every scope.

    Never expose directly to public REST routes, MCP tools, or agent nodes.
    Returns the number of revoked active tokens.
    """
    effective_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    try:
        user = session.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise AccountNotFoundError("User not found.")
        user.is_active = False
        user.updated_at = max(effective_at, to_utc(user.created_at))
        revoked = auth_repository.revoke_all_user_tokens(
            session,
            user_id=user.id,
            revoked_at=effective_at,
        )
        session.commit()
        return revoked
    except Exception:
        session.rollback()
        raise


def internal_reactivate_user(
    session: Session,
    *,
    user_id: UUID,
    now: datetime | None = None,
) -> None:
    """INTERNAL ONLY: Re-enable a deactivated (non-anonymized) user account.

    Previously revoked tokens remain revoked; the user must re-authenticate.
    """
    effective_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    try:
        user = session.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise AccountNotFoundError("User not found.")
        if user.email and user.email.endswith("@anonymized.invalid"):
            raise AccountConflictError("Anonymized accounts cannot be reactivated.")
        user.is_active = True
        user.updated_at = max(effective_at, to_utc(user.created_at))
        session.commit()
    except Exception:
        session.rollback()
        raise


def internal_anonymize_user(
    session: Session,
    *,
    user_id: UUID,
    now: datetime | None = None,
) -> dict[str, int]:
    """INTERNAL ONLY: Anonymize PII while preserving immutable orders, carts, and FKs.

    - Never hard-deletes the `users` row or historical `orders`/`order_items`/`carts`.
    - Assigns a unique placeholder email (`deleted-<user_id>@anonymized.invalid`)
      and an unusable Argon2id hash of random entropy (satisfies DB CHECK constraints).
    - Clears profile PII (`delivery_address`, coordinates, budget, allergens).
    - Revokes ALL active tokens across every scope.
    - Cancels `available` pending previews without disturbing `leased`,
      `reconciliation_required`, or `consumed` records.
    """
    effective_at = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    unusable_hash = hash_password(generate_opaque_token() + generate_opaque_token())
    try:
        user = session.scalar(select(User).where(User.id == user_id).with_for_update())
        if user is None:
            raise AccountNotFoundError("User not found.")

        user.email = f"deleted-{user.id}@anonymized.invalid"
        user.password_hash = unusable_hash
        user.is_active = False
        user.updated_at = max(effective_at, to_utc(user.created_at))

        profile = session.scalar(
            select(UserProfile).where(UserProfile.user_id == user.id).with_for_update()
        )
        if profile is not None:
            profile.diet = "nonveg"
            profile.city = "Anonymized"
            profile.budget = None
            profile.delivery_address = None
            profile.delivery_lat = None
            profile.delivery_lng = None
            profile.updated_at = func.now()  # type: ignore[assignment]
            session.execute(
                delete(UserProfileAllergen).where(
                    UserProfileAllergen.user_id == user.id
                )
            )

        revoked_tokens = auth_repository.revoke_all_user_tokens(
            session,
            user_id=user.id,
            revoked_at=effective_at,
        )
        cancelled_previews = int(
            session.execute(
                update(AgentPendingPreview)
                .where(
                    AgentPendingPreview.user_id == user.id,
                    AgentPendingPreview.status == "available",
                )
                .values(status="cancelled", cancelled_at=effective_at)
            ).rowcount
            or 0
        )
        closed_convs = int(
            session.execute(
                update(AgentConversation)
                .where(
                    AgentConversation.user_id == user.id,
                    AgentConversation.status.in_(("active", "awaiting_confirmation")),
                )
                .values(
                    status="closed",
                    updated_at=func.greatest(effective_at, AgentConversation.created_at),
                )
            ).rowcount
            or 0
        )
        session.commit()
        return {
            "revoked_tokens": revoked_tokens,
            "cancelled_previews": cancelled_previews,
            "closed_conversations": closed_convs,
        }
    except Exception:
        session.rollback()
        raise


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
