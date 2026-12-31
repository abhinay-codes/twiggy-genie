"""Persistence foundation for LangGraph conversations, checkpoints, and preview secret vault.

Includes:
1. Conversation ownership CRUD (`agent_conversations`) enforcing strict `user_id`
   isolation and expiration before any checkpoint may be accessed.
2. Encrypted single-use checkout-token vault (`agent_pending_previews`) using
   dedicated Fernet encryption (`AGENT_SECRET_ENCRYPTION_KEY`) — never reusing
   `GEMINI_API_KEY` or bearer tokens, and never logging plaintext secrets.
3. Synchronous PostgreSQL `PostgresSaver` manager isolated inside a dedicated
   PostgreSQL schema (`langgraph_checkpoints`), invoked on worker threads when
   called from async FastAPI handlers to avoid Windows event-loop conflicts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import threading
from typing import Any, Callable, TypeVar
from uuid import UUID, uuid4

import anyio
import psycopg
from cryptography.fernet import Fernet, InvalidToken
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import SecretStr
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent.config import (
    AgentRuntimeConfig,
    get_agent_config,
    to_psycopg_dsn,
    validate_schema_name,
)
from app.core.config import get_settings
from app.core.exceptions import DomainError
from app.core.utils import quantize_money, to_utc
from app.models.agent import AgentConversation, AgentPendingPreview

T = TypeVar("T")

ALLOWED_CONVERSATION_STATUSES: frozenset[str] = frozenset(
    {"active", "awaiting_confirmation", "completed", "expired", "closed"}
)
ALLOWED_PREVIEW_STATUSES: frozenset[str] = frozenset(
    {
        "available",
        "leased",
        "reconciliation_required",
        "consumed",
        "cancelled",
        "superseded",
    }
)
ACTIVE_PREVIEW_STATUSES: tuple[str, ...] = (
    "available",
    "leased",
    "reconciliation_required",
)
DEFAULT_PREVIEW_LEASE_SECONDS = 30
DEFAULT_TURN_LOCK_LEASE_SECONDS = 60


# ---------------------------------------------------------------------------
# Structured domain exceptions
# ---------------------------------------------------------------------------


class ConversationNotFoundError(DomainError, LookupError):
    """Raised when a conversation does not exist or belongs to another user."""

    default_code = "CONVERSATION_NOT_FOUND"


class ConversationExpiredError(DomainError, ValueError):
    """Raised when attempting to resume an expired conversation."""

    default_code = "CONVERSATION_EXPIRED"


class ConversationBusyError(DomainError, RuntimeError):
    """Raised when another chat turn already holds an active lease on this conversation."""

    default_code = "CONVERSATION_BUSY"


class SecretVaultConfigError(DomainError, RuntimeError):
    """Raised when the dedicated preview-vault encryption key is missing or invalid."""

    default_code = "SECRET_VAULT_MISCONFIGURED"


class SecretVaultDecryptionError(DomainError, ValueError):
    """Raised when decrypting a vault secret fails (e.g., wrong key or corrupted ciphertext)."""

    default_code = "SECRET_VAULT_DECRYPTION_FAILED"


class PreviewSecretNotFoundError(DomainError, LookupError):
    """Raised when no matching preview secret exists for `(user_id, conversation_id, preview_id)`."""

    default_code = "PREVIEW_SECRET_NOT_FOUND"


class PreviewSecretExpiredError(DomainError, ValueError):
    """Raised when a pending preview vault entry has expired."""

    default_code = "PREVIEW_SECRET_EXPIRED"


class PreviewSecretConsumedError(DomainError, ValueError):
    """Raised when a pending preview vault entry has already been consumed."""

    default_code = "PREVIEW_SECRET_ALREADY_CONSUMED"


class PreviewSecretConflictError(DomainError, ValueError):
    """Raised when an active vault entry already exists for the same `preview_id`."""

    default_code = "PREVIEW_SECRET_CONFLICT"


class PreviewSecretLeasedError(DomainError, ValueError):
    """Raised when a pending preview secret is currently leased by another confirmation attempt."""

    default_code = "PREVIEW_SECRET_LEASED"


class PreviewSecretReconciliationRequiredError(DomainError, ValueError):
    """Raised when an ambiguous order placement left the preview blocked pending reconciliation."""

    default_code = "PREVIEW_SECRET_RECONCILIATION_REQUIRED"


class PreviewSecretCancelledError(DomainError, ValueError):
    """Raised when a pending preview secret was cancelled by the user."""

    default_code = "PREVIEW_SECRET_CANCELLED"


class PreviewSecretSupersededError(DomainError, ValueError):
    """Raised when a pending preview secret was superseded by a newer cart mutation or preview."""

    default_code = "PREVIEW_SECRET_SUPERSEDED"


# ---------------------------------------------------------------------------
# Fernet encryption helpers (dedicated key only)
# ---------------------------------------------------------------------------


def _build_fernet(encryption_key: SecretStr | None) -> Fernet:
    if encryption_key is None:
        raise SecretVaultConfigError(
            "AGENT_SECRET_ENCRYPTION_KEY is not configured."
        )
    raw = encryption_key.get_secret_value().strip()
    if not raw:
        raise SecretVaultConfigError(
            "AGENT_SECRET_ENCRYPTION_KEY is not configured."
        )
    try:
        return Fernet(raw.encode("ascii"))
    except Exception as exc:
        raise SecretVaultConfigError(
            "AGENT_SECRET_ENCRYPTION_KEY is not a valid Fernet key."
        ) from exc


def encrypt_preview_secret(
    plaintext: str,
    *,
    encryption_key: SecretStr | None,
) -> str:
    """Encrypt a checkout confirmation token using the dedicated Fernet key."""
    if not plaintext or not plaintext.strip():
        raise ValueError("Cannot encrypt an empty confirmation token.")
    fernet = _build_fernet(encryption_key)
    return fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_preview_secret(
    ciphertext: str,
    *,
    encryption_key: SecretStr | None,
) -> str:
    """Decrypt a stored checkout confirmation token using the dedicated Fernet key."""
    if not ciphertext or not ciphertext.strip():
        raise SecretVaultDecryptionError("Stored ciphertext is empty.")
    fernet = _build_fernet(encryption_key)
    try:
        return fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError) as exc:
        raise SecretVaultDecryptionError(
            "Failed to decrypt pending preview secret."
        ) from exc


@dataclass(frozen=True, slots=True)
class ClaimedPreviewSecrets:
    """Decrypted single-use tokens returned ONLY inside trusted backend execution."""

    id: UUID
    conversation_id: UUID
    user_id: UUID
    preview_id: UUID
    confirmation_token: str = field(repr=False)
    high_value_confirmation_token: str | None = field(default=None, repr=False)
    total_amount: Decimal = Decimal("0.00")
    consumed_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class LeasedPreviewSecrets:
    """Decrypted tokens reserved under an exclusive fencing `lease_token`.

    Both token fields use `repr=False` to prevent accidental logging or dumps.
    """

    id: UUID
    conversation_id: UUID
    user_id: UUID
    preview_id: UUID
    lease_token: UUID
    confirmation_token: str = field(repr=False)
    high_value_confirmation_token: str | None = field(default=None, repr=False)
    total_amount: Decimal = Decimal("0.00")
    leased_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    lease_expires_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = field(default_factory=lambda: datetime.now(UTC))


# ---------------------------------------------------------------------------
# Conversation ownership operations (`agent_conversations`)
# ---------------------------------------------------------------------------


def create_conversation(
    session: Session,
    *,
    user_id: UUID,
    ttl_seconds: int | None = None,
    status: str = "active",
    now: datetime | None = None,
) -> AgentConversation:
    """Create a new conversation owned strictly by `user_id`."""
    if not isinstance(user_id, UUID):
        raise ValueError("user_id must be a valid UUID.")
    if status not in ALLOWED_CONVERSATION_STATUSES:
        raise ValueError(f"Unsupported conversation status: {status!r}.")
    effective_ttl = (
        ttl_seconds
        if ttl_seconds is not None
        else get_agent_config().conversation_ttl_seconds
    )
    if effective_ttl <= 0:
        raise ValueError("ttl_seconds must be positive.")

    created_at = to_utc(now) if now is not None else datetime.now(UTC)
    expires_at = created_at + timedelta(seconds=effective_ttl)
    conversation = AgentConversation(
        user_id=user_id,
        status=status,
        created_at=created_at,
        updated_at=created_at,
        expires_at=expires_at,
    )
    try:
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
        return conversation
    except Exception:
        session.rollback()
        raise


def get_owned_conversation(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    require_unexpired: bool = True,
    now: datetime | None = None,
) -> AgentConversation:
    """Fetch a conversation strictly owned by `user_id`, rejecting cross-user and expired access."""
    if not isinstance(user_id, UUID):
        raise ConversationNotFoundError("Conversation not found.")

    row = session.scalar(
        select(AgentConversation).where(
            AgentConversation.conversation_id == conversation_id,
            AgentConversation.user_id == user_id,
        )
    )
    if row is None:
        raise ConversationNotFoundError("Conversation not found.")

    if require_unexpired:
        check_time = to_utc(now) if now is not None else datetime.now(UTC)
        if row.status == "expired" or to_utc(row.expires_at) <= check_time:
            raise ConversationExpiredError(
                "Conversation has expired.",
                details={"conversation_id": str(conversation_id)},
            )
    return row


def update_conversation_status(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    status: str,
    now: datetime | None = None,
) -> AgentConversation:
    """Update status for an owned conversation."""
    if status not in ALLOWED_CONVERSATION_STATUSES:
        raise ValueError(f"Unsupported conversation status: {status!r}.")
    check_time = to_utc(now) if now is not None else datetime.now(UTC)

    try:
        row = get_owned_conversation(
            session,
            conversation_id=conversation_id,
            user_id=user_id,
            require_unexpired=(status != "expired"),
            now=check_time,
        )
        row.status = status
        row.updated_at = max(check_time, to_utc(row.created_at))
        session.commit()
        session.refresh(row)
        return row
    except Exception:
        session.rollback()
        raise


def acquire_conversation_turn_lock(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    lease_seconds: int = DEFAULT_TURN_LOCK_LEASE_SECONDS,
    now: datetime | None = None,
) -> UUID:
    """Atomically acquire a cross-worker turn-serialization lease on `agent_conversations`.

    Uses nullable lease columns (`active_turn_token`, `active_turn_expires_at`)
    rather than session-level advisory locks so zero pooled DB connections are
    held across LLM/MCP HTTP I/O. Expired leases are reclaimed automatically.
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive.")
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    turn_token = uuid4()
    lease_expires_at = check_time + timedelta(seconds=lease_seconds)
    try:
        stmt = (
            update(AgentConversation)
            .where(
                AgentConversation.conversation_id == conversation_id,
                AgentConversation.user_id == user_id,
                AgentConversation.status != "expired",
                AgentConversation.expires_at > check_time,
                or_(
                    AgentConversation.active_turn_token.is_(None),
                    AgentConversation.active_turn_expires_at <= check_time,
                ),
            )
            .values(
                active_turn_token=turn_token,
                active_turn_expires_at=lease_expires_at,
                updated_at=func.greatest(check_time, AgentConversation.created_at),
            )
            .returning(AgentConversation.active_turn_token)
        )
        acquired = session.scalar(stmt)
        if acquired is None:
            # Diagnose ownership/expiry vs. active concurrent turn.
            get_owned_conversation(
                session,
                conversation_id=conversation_id,
                user_id=user_id,
                require_unexpired=True,
                now=check_time,
            )
            raise ConversationBusyError(
                "Another request is currently processing this conversation. Please wait and try again.",
                details={"conversation_id": str(conversation_id)},
            )
        session.commit()
        return acquired
    except Exception:
        session.rollback()
        raise


def release_conversation_turn_lock(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    turn_token: UUID,
) -> bool:
    """Release the per-conversation turn lease strictly matching our fencing `turn_token`."""
    try:
        stmt = (
            update(AgentConversation)
            .where(
                AgentConversation.conversation_id == conversation_id,
                AgentConversation.user_id == user_id,
                AgentConversation.active_turn_token == turn_token,
            )
            .values(
                active_turn_token=None,
                active_turn_expires_at=None,
            )
            .returning(AgentConversation.conversation_id)
        )
        released = session.scalar(stmt)
        session.commit()
        return released is not None
    except Exception:
        session.rollback()
        raise


# ---------------------------------------------------------------------------
# Encrypted pending-preview secret vault (`agent_pending_previews`)
# ---------------------------------------------------------------------------


def store_pending_preview_secret(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    preview_id: UUID,
    confirmation_token: str,
    high_value_confirmation_token: str | None = None,
    total_amount: Decimal,
    encryption_key: SecretStr | None,
    ttl_seconds: int | None = None,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> AgentPendingPreview:
    """Encrypt and persist checkout confirmation tokens bound to `(user_id, conversation_id, preview_id)`."""
    created_at = to_utc(now) if now is not None else datetime.now(UTC)

    # Verify caller owns an active, unexpired conversation before storing secrets.
    get_owned_conversation(
        session,
        conversation_id=conversation_id,
        user_id=user_id,
        require_unexpired=True,
        now=created_at,
    )

    norm_total = quantize_money(total_amount)
    if norm_total <= Decimal("0.00"):
        raise ValueError("total_amount must be positive.")

    if expires_at is not None:
        effective_expiry = to_utc(expires_at)
    else:
        effective_ttl = (
            ttl_seconds
            if ttl_seconds is not None
            else get_agent_config().pending_preview_ttl_seconds
        )
        effective_expiry = created_at + timedelta(seconds=effective_ttl)
    if effective_expiry <= created_at:
        raise ValueError("expires_at must be later than created_at.")

    enc_confirm = encrypt_preview_secret(
        confirmation_token, encryption_key=encryption_key
    )
    enc_hv = (
        encrypt_preview_secret(
            high_value_confirmation_token, encryption_key=encryption_key
        )
        if high_value_confirmation_token is not None
        else None
    )

    record = AgentPendingPreview(
        conversation_id=conversation_id,
        user_id=user_id,
        preview_id=preview_id,
        encrypted_confirmation_token=enc_confirm,
        encrypted_high_value_confirmation_token=enc_hv,
        total_amount=norm_total,
        expires_at=effective_expiry,
        created_at=created_at,
    )
    try:
        session.add(record)
        session.commit()
        session.refresh(record)
        return record
    except IntegrityError as exc:
        session.rollback()
        raise PreviewSecretConflictError(
            "An active pending preview secret already exists for this preview."
        ) from exc
    except Exception:
        session.rollback()
        raise


def claim_pending_preview_secret(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    preview_id: UUID,
    encryption_key: SecretStr | None,
    now: datetime | None = None,
) -> ClaimedPreviewSecrets:
    """Atomically claim and decrypt a pending preview secret (prevents replay)."""
    check_time = to_utc(now) if now is not None else datetime.now(UTC)

    # Verify conversation ownership and active lifetime first.
    get_owned_conversation(
        session,
        conversation_id=conversation_id,
        user_id=user_id,
        require_unexpired=True,
        now=check_time,
    )

    try:
        # Validate encryption key BEFORE consuming row so misconfig never burns a preview.
        _build_fernet(encryption_key)

        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.preview_id == preview_id,
                AgentPendingPreview.conversation_id == conversation_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "available",
                AgentPendingPreview.consumed_at.is_(None),
                AgentPendingPreview.expires_at > check_time,
            )
            .values(status="consumed", consumed_at=check_time)
            .returning(AgentPendingPreview)
        )
        claimed = session.execute(stmt).scalar_one_or_none()

        if claimed is None:
            existing = session.scalar(
                select(AgentPendingPreview).where(
                    AgentPendingPreview.preview_id == preview_id,
                    AgentPendingPreview.conversation_id == conversation_id,
                    AgentPendingPreview.user_id == user_id,
                )
            )
            _raise_for_unclaimable_preview(existing, check_time)

        # Decrypt inside transaction so wrong-key errors roll back `consumed_at`.
        plain_confirm = decrypt_preview_secret(
            claimed.encrypted_confirmation_token,
            encryption_key=encryption_key,
        )
        plain_hv = (
            decrypt_preview_secret(
                claimed.encrypted_high_value_confirmation_token,
                encryption_key=encryption_key,
            )
            if claimed.encrypted_high_value_confirmation_token is not None
            else None
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    assert claimed.consumed_at is not None
    return ClaimedPreviewSecrets(
        id=claimed.id,
        conversation_id=claimed.conversation_id,
        user_id=claimed.user_id,
        preview_id=claimed.preview_id,
        confirmation_token=plain_confirm,
        high_value_confirmation_token=plain_hv,
        total_amount=claimed.total_amount,
        consumed_at=to_utc(claimed.consumed_at),
    )


def _raise_for_unclaimable_preview(
    existing: AgentPendingPreview | None,
    check_time: datetime,
) -> None:
    if existing is None:
        raise PreviewSecretNotFoundError("Pending preview secret not found.")
    if existing.status == "consumed" or existing.consumed_at is not None:
        raise PreviewSecretConsumedError(
            "Pending preview secret has already been consumed."
        )
    if existing.status == "leased":
        raise PreviewSecretLeasedError(
            "Order confirmation is already in progress for this preview."
        )
    if existing.status == "reconciliation_required":
        raise PreviewSecretReconciliationRequiredError(
            "Previous order attempt for this preview has an unknown outcome and requires reconciliation."
        )
    if existing.status == "cancelled":
        raise PreviewSecretCancelledError(
            "Pending preview has been cancelled."
        )
    if existing.status == "superseded":
        raise PreviewSecretSupersededError(
            "Pending preview has been superseded by a newer cart change or preview."
        )
    if to_utc(existing.expires_at) <= check_time:
        raise PreviewSecretExpiredError("Pending preview secret has expired.")
    raise PreviewSecretConflictError("Pending preview secret cannot be reserved.")


def get_latest_pending_preview(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    statuses: tuple[str, ...] = ACTIVE_PREVIEW_STATUSES,
) -> AgentPendingPreview | None:
    """Return the latest vault metadata row for `(user_id, conversation_id)` without decrypting tokens."""
    stmt = (
        select(AgentPendingPreview)
        .where(
            AgentPendingPreview.conversation_id == conversation_id,
            AgentPendingPreview.user_id == user_id,
            AgentPendingPreview.status.in_(statuses),
        )
        .order_by(AgentPendingPreview.created_at.desc(), AgentPendingPreview.id.desc())
        .limit(1)
    )
    return session.scalar(stmt)


def get_pending_preview_for_owner(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    preview_id: UUID,
) -> AgentPendingPreview | None:
    """Fetch a vault metadata row strictly scoped to `(user_id, conversation_id, preview_id)`."""
    return session.scalar(
        select(AgentPendingPreview)
        .where(
            AgentPendingPreview.conversation_id == conversation_id,
            AgentPendingPreview.user_id == user_id,
            AgentPendingPreview.preview_id == preview_id,
        )
        .order_by(AgentPendingPreview.created_at.desc(), AgentPendingPreview.id.desc())
        .limit(1)
    )


def lease_pending_preview_secret(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    preview_id: UUID,
    encryption_key: SecretStr | None,
    lease_seconds: int = DEFAULT_PREVIEW_LEASE_SECONDS,
    now: datetime | None = None,
) -> LeasedPreviewSecrets:
    """Atomically transition `available -> leased` and decrypt tokens under an exclusive fence.

    - Only succeeds when owned by `(user_id, conversation_id)`, unexpired, and
      strictly in `available` status (never double-leases or touches
      `reconciliation_required`).
    - Decryption failures roll back the lease cleanly so misconfiguration never
      leaves a row stuck in `leased`.
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive.")
    check_time = to_utc(now) if now is not None else datetime.now(UTC)

    get_owned_conversation(
        session,
        conversation_id=conversation_id,
        user_id=user_id,
        require_unexpired=True,
        now=check_time,
    )

    lease_token = uuid4()
    lease_expires_at = check_time + timedelta(seconds=lease_seconds)

    try:
        _build_fernet(encryption_key)

        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.preview_id == preview_id,
                AgentPendingPreview.conversation_id == conversation_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "available",
                AgentPendingPreview.consumed_at.is_(None),
                AgentPendingPreview.expires_at > check_time,
            )
            .values(
                status="leased",
                lease_token=lease_token,
                leased_at=check_time,
                lease_expires_at=lease_expires_at,
            )
            .returning(AgentPendingPreview)
        )
        leased = session.execute(stmt).scalar_one_or_none()

        if leased is None:
            existing = get_pending_preview_for_owner(
                session,
                conversation_id=conversation_id,
                user_id=user_id,
                preview_id=preview_id,
            )
            _raise_for_unclaimable_preview(existing, check_time)

        plain_confirm = decrypt_preview_secret(
            leased.encrypted_confirmation_token,
            encryption_key=encryption_key,
        )
        plain_hv = (
            decrypt_preview_secret(
                leased.encrypted_high_value_confirmation_token,
                encryption_key=encryption_key,
            )
            if leased.encrypted_high_value_confirmation_token is not None
            else None
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    assert leased.lease_token is not None
    assert leased.leased_at is not None
    assert leased.lease_expires_at is not None
    return LeasedPreviewSecrets(
        id=leased.id,
        conversation_id=leased.conversation_id,
        user_id=leased.user_id,
        preview_id=leased.preview_id,
        lease_token=leased.lease_token,
        confirmation_token=plain_confirm,
        high_value_confirmation_token=plain_hv,
        total_amount=leased.total_amount,
        leased_at=to_utc(leased.leased_at),
        lease_expires_at=to_utc(leased.lease_expires_at),
        expires_at=to_utc(leased.expires_at),
    )


def consume_leased_preview_secret(
    session: Session,
    *,
    vault_id: UUID,
    user_id: UUID,
    lease_token: UUID,
    order_id: UUID,
    now: datetime | None = None,
) -> AgentPendingPreview:
    """Atomically finalize `leased -> consumed` using the caller's exact fencing `lease_token`."""
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    try:
        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.id == vault_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "leased",
                AgentPendingPreview.lease_token == lease_token,
            )
            .values(
                status="consumed",
                consumed_at=check_time,
                order_id=order_id,
                lease_token=None,
                lease_expires_at=None,
                last_failure_code=None,
            )
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise PreviewSecretConflictError(
                "Unable to mark preview consumed; lease token no longer matches."
            )
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


def release_leased_preview_secret(
    session: Session,
    *,
    vault_id: UUID,
    user_id: UUID,
    lease_token: UUID,
    reason_code: str,
) -> AgentPendingPreview:
    """Release `leased -> available` ONLY when non-placement has been proven."""
    try:
        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.id == vault_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "leased",
                AgentPendingPreview.lease_token == lease_token,
            )
            .values(
                status="available",
                lease_token=None,
                leased_at=None,
                lease_expires_at=None,
                last_failure_code=reason_code[:64],
            )
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise PreviewSecretConflictError(
                "Unable to release preview lease; lease token no longer matches."
            )
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


def cancel_leased_preview_secret(
    session: Session,
    *,
    vault_id: UUID,
    user_id: UUID,
    lease_token: UUID,
    reason_code: str,
    now: datetime | None = None,
) -> AgentPendingPreview:
    """Atomically transition `leased -> cancelled` in a single statement/commit.

    Eliminates the race window of releasing a lease in one commit and cancelling
    it in a second commit after terminal proven non-placement errors (e.g.,
    `PRICE_DRIFT`, `PREVIEW_EXPIRED`, `PREVIEW_NOT_FOUND`).
    """
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    try:
        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.id == vault_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "leased",
                AgentPendingPreview.lease_token == lease_token,
            )
            .values(
                status="cancelled",
                cancelled_at=check_time,
                lease_token=None,
                lease_expires_at=None,
                last_failure_code=reason_code[:64],
            )
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise PreviewSecretConflictError(
                "Unable to cancel preview lease; lease token no longer matches."
            )
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


def mark_preview_reconciliation_required(
    session: Session,
    *,
    vault_id: UUID,
    user_id: UUID,
    lease_token: UUID,
    reason_code: str,
) -> AgentPendingPreview:
    """Block a leased preview in `reconciliation_required` after an ambiguous outcome."""
    try:
        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.id == vault_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "leased",
                AgentPendingPreview.lease_token == lease_token,
            )
            .values(
                status="reconciliation_required",
                lease_token=None,
                lease_expires_at=None,
                last_failure_code=reason_code[:64],
            )
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise PreviewSecretConflictError(
                "Unable to mark preview for reconciliation; lease token no longer matches."
            )
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


def mark_stale_lease_for_reconciliation(
    session: Session,
    *,
    vault_id: UUID,
    user_id: UUID,
    now: datetime | None = None,
) -> AgentPendingPreview | None:
    """Move an expired `leased` row into `reconciliation_required` (NEVER back to `available`)."""
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    try:
        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.id == vault_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status == "leased",
                AgentPendingPreview.lease_expires_at <= check_time,
            )
            .values(
                status="reconciliation_required",
                lease_token=None,
                lease_expires_at=None,
                last_failure_code="LEASE_EXPIRED_UNKNOWN_OUTCOME",
            )
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalar_one_or_none()
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


def reconcile_preview_secret_with_order(
    session: Session,
    *,
    vault_id: UUID,
    user_id: UUID,
    order_id: UUID,
    now: datetime | None = None,
) -> AgentPendingPreview | None:
    """Resolve `leased` or `reconciliation_required` -> `consumed` once an Order row is proven."""
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    try:
        stmt = (
            update(AgentPendingPreview)
            .where(
                AgentPendingPreview.id == vault_id,
                AgentPendingPreview.user_id == user_id,
                AgentPendingPreview.status.in_(("leased", "reconciliation_required")),
            )
            .values(
                status="consumed",
                consumed_at=check_time,
                order_id=order_id,
                lease_token=None,
                lease_expires_at=None,
                last_failure_code=None,
            )
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalar_one_or_none()
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


def supersede_pending_previews_for_conversation(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    exclude_preview_id: UUID | None = None,
    now: datetime | None = None,
) -> int:
    """Mark all `available` previews in a conversation as `superseded`.

    Never touches `leased`, `reconciliation_required`, or `consumed` entries.
    """
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    try:
        conditions = [
            AgentPendingPreview.conversation_id == conversation_id,
            AgentPendingPreview.user_id == user_id,
            AgentPendingPreview.status == "available",
        ]
        if exclude_preview_id is not None:
            conditions.append(AgentPendingPreview.preview_id != exclude_preview_id)
        stmt = (
            update(AgentPendingPreview)
            .where(*conditions)
            .values(status="superseded", superseded_at=check_time)
        )
        result = session.execute(stmt)
        session.commit()
        return int(result.rowcount or 0)
    except Exception:
        session.rollback()
        raise


def cancel_pending_preview_for_conversation(
    session: Session,
    *,
    conversation_id: UUID,
    user_id: UUID,
    preview_id: UUID | None = None,
    now: datetime | None = None,
) -> AgentPendingPreview:
    """Cancel an `available` pending preview when the user explicitly rejects confirmation.

    Refuses to cancel `leased`, `reconciliation_required`, or `consumed` rows so
    an in-flight or completed order is never falsely presented as cancelled.
    """
    check_time = to_utc(now) if now is not None else datetime.now(UTC)
    try:
        conditions = [
            AgentPendingPreview.conversation_id == conversation_id,
            AgentPendingPreview.user_id == user_id,
            AgentPendingPreview.status == "available",
        ]
        if preview_id is not None:
            conditions.append(AgentPendingPreview.preview_id == preview_id)

        stmt = (
            update(AgentPendingPreview)
            .where(*conditions)
            .values(status="cancelled", cancelled_at=check_time)
            .returning(AgentPendingPreview)
        )
        row = session.execute(stmt).scalars().first()
        if row is None:
            existing = (
                get_pending_preview_for_owner(
                    session,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    preview_id=preview_id,
                )
                if preview_id is not None
                else get_latest_pending_preview(
                    session,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    statuses=("available", "leased", "reconciliation_required", "consumed"),
                )
            )
            _raise_for_unclaimable_preview(existing, check_time)
        session.commit()
        return row
    except Exception:
        session.rollback()
        raise


# ---------------------------------------------------------------------------
# PostgreSQL LangGraph Checkpointer (`PostgresSaver`, dedicated schema)
# ---------------------------------------------------------------------------


class AsyncBridgeCheckpointer(BaseCheckpointSaver):
    """Bridges synchronous `PostgresSaver` onto async `graph.ainvoke()` via worker threads.

    Avoids Windows `ProactorEventLoop` / `psycopg` async conflicts while never
    blocking FastAPI's asyncio event loop during PostgreSQL checkpoint I/O.
    """

    def __init__(self, sync_saver: PostgresSaver) -> None:
        super().__init__(serde=sync_saver.serde)
        self._sync = sync_saver

    def get_tuple(self, config):  # type: ignore[override]
        return self._sync.get_tuple(config)

    def list(self, config, *, filter=None, before=None, limit=None):  # type: ignore[override]
        return self._sync.list(config, filter=filter, before=before, limit=limit)

    def put(self, config, checkpoint, metadata, new_versions):  # type: ignore[override]
        return self._sync.put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):  # type: ignore[override]
        return self._sync.put_writes(config, writes, task_id, task_path=task_path)

    def delete_thread(self, thread_id):  # type: ignore[override]
        return self._sync.delete_thread(thread_id)

    def get_next_version(self, current, channel):  # type: ignore[override]
        return self._sync.get_next_version(current, channel)

    async def aget_tuple(self, config):  # type: ignore[override]
        return await anyio.to_thread.run_sync(lambda: self._sync.get_tuple(config))

    async def alist(self, config, *, filter=None, before=None, limit=None):  # type: ignore[override]
        rows = await anyio.to_thread.run_sync(
            lambda: list(self._sync.list(config, filter=filter, before=before, limit=limit))
        )
        for row in rows:
            yield row

    async def aput(self, config, checkpoint, metadata, new_versions):  # type: ignore[override]
        return await anyio.to_thread.run_sync(
            lambda: self._sync.put(config, checkpoint, metadata, new_versions)
        )

    async def aput_writes(self, config, writes, task_id, task_path=""):  # type: ignore[override]
        return await anyio.to_thread.run_sync(
            lambda: self._sync.put_writes(config, writes, task_id, task_path=task_path)
        )

    async def adelete_thread(self, thread_id):  # type: ignore[override]
        return await anyio.to_thread.run_sync(lambda: self._sync.delete_thread(thread_id))


REQUIRED_CHECKPOINT_TABLES: tuple[str, ...] = (
    "checkpoint_migrations",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
)
EXPECTED_CHECKPOINT_MIGRATION_VERSION: int = len(PostgresSaver.MIGRATIONS) - 1
DEFAULT_CHECKPOINTER_CLOSE_TIMEOUT_SECONDS: float = 5.0


class PostgresCheckpointerManager:
    """Manages a synchronous `PostgresSaver` bound to an isolated PostgreSQL schema.

    Uses synchronous `psycopg_pool.ConnectionPool` (avoiding Windows
    `ProactorEventLoop` / `psycopg` async conflicts) with `run_in_thread()` for
    non-blocking invocation from async FastAPI routes.

    Least-privilege behavior:
    - Always verifies schema/table readiness read-only before opening the pool.
    - When all required tables and migration version are already present, skips
      ALL DDL so runtime DB roles only need `USAGE` + `SELECT/INSERT/UPDATE/DELETE`.
    - When schema is missing or outdated, runs DDL ONLY if `auto_setup` is enabled
      (default `True` in dev/test, `False` in staging/production).
    """

    def __init__(
        self,
        *,
        database_url: str | None = None,
        schema_name: str | None = None,
        min_size: int | None = None,
        max_size: int | None = None,
        connect_timeout_seconds: int | None = None,
        statement_timeout_ms: int | None = None,
        pool_timeout_seconds: float | None = None,
        pool_recycle_seconds: float | None = None,
        auto_setup: bool | None = None,
    ) -> None:
        cfg: AgentRuntimeConfig = get_agent_config()
        app_settings = get_settings()
        self.dsn = to_psycopg_dsn(database_url if database_url is not None else cfg.database_url)
        self.schema_name = validate_schema_name(
            schema_name if schema_name is not None else cfg.checkpoint_schema
        )
        eff_min = (
            min_size
            if min_size is not None
            else app_settings.checkpointer_pool_min_size
        )
        eff_max = (
            max_size
            if max_size is not None
            else app_settings.checkpointer_pool_max_size
        )
        if eff_min < 1 or eff_max < eff_min:
            raise ValueError("Invalid checkpointer pool bounds; expected 1 <= min_size <= max_size.")
        self._min_size = eff_min
        self._max_size = eff_max
        self._connect_timeout_seconds = int(
            connect_timeout_seconds
            if connect_timeout_seconds is not None
            else app_settings.db_connect_timeout_seconds
        )
        self._statement_timeout_ms = int(
            statement_timeout_ms
            if statement_timeout_ms is not None
            else app_settings.db_statement_timeout_ms
        )
        self._pool_timeout_seconds = float(
            pool_timeout_seconds
            if pool_timeout_seconds is not None
            else app_settings.db_pool_timeout
        )
        self._pool_recycle_seconds = float(
            pool_recycle_seconds
            if pool_recycle_seconds is not None
            else app_settings.db_pool_recycle
        )
        self._auto_setup = (
            bool(auto_setup)
            if auto_setup is not None
            else app_settings.checkpointer_auto_setup_enabled
        )
        self._lock = threading.Lock()
        self._pool: ConnectionPool | None = None
        self._saver: PostgresSaver | None = None

    def _runtime_conn_kwargs(self) -> dict[str, Any]:
        return {
            "autocommit": True,
            "prepare_threshold": 0,
            "connect_timeout": self._connect_timeout_seconds,
            "row_factory": dict_row,
            "options": (
                f"-c search_path={self.schema_name},public "
                f"-c statement_timeout={self._statement_timeout_ms}"
            ),
        }

    def verify_schema_ready(self) -> tuple[bool, list[str], int | None]:
        """Read-only check confirming required checkpointer tables and migration version exist."""
        with psycopg.connect(
            self.dsn,
            autocommit=True,
            connect_timeout=self._connect_timeout_seconds,
            options=f"-c statement_timeout={self._statement_timeout_ms}",
        ) as conn:
            with conn.cursor() as cur:
                missing: list[str] = []
                for table_name in REQUIRED_CHECKPOINT_TABLES:
                    qualified = f"{self.schema_name}.{table_name}"
                    cur.execute("SELECT to_regclass(%s)", (qualified,))
                    row = cur.fetchone()
                    if row is None or row[0] is None:
                        missing.append(table_name)
                if missing:
                    return False, missing, None

                cur.execute(
                    sql.SQL("SELECT COALESCE(MAX(v), -1) FROM {}.{}").format(
                        sql.Identifier(self.schema_name),
                        sql.Identifier("checkpoint_migrations"),
                    )
                )
                ver_row = cur.fetchone()
                version = int(ver_row[0]) if ver_row is not None and ver_row[0] is not None else -1
                return version >= EXPECTED_CHECKPOINT_MIGRATION_VERSION, [], version

    def _provision_schema(self) -> None:
        """Create schema and run `PostgresSaver.setup()` on a dedicated migration connection.

        Omits runtime `statement_timeout` so `CREATE INDEX CONCURRENTLY` does not abort mid-build.
        """
        with psycopg.connect(
            self.dsn,
            autocommit=True,
            connect_timeout=self._connect_timeout_seconds,
            prepare_threshold=0,
            row_factory=dict_row,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                        sql.Identifier(self.schema_name)
                    )
                )
                cur.execute(
                    sql.SQL("SET search_path TO {}, public").format(
                        sql.Identifier(self.schema_name)
                    )
                )
            PostgresSaver(conn).setup()

    def _open_runtime_pool(self) -> tuple[ConnectionPool, PostgresSaver]:
        pool_kwargs: dict[str, Any] = {
            "conninfo": self.dsn,
            "min_size": self._min_size,
            "max_size": self._max_size,
            "timeout": self._pool_timeout_seconds,
            "kwargs": self._runtime_conn_kwargs(),
            "open": True,
        }
        if self._pool_recycle_seconds > 0:
            pool_kwargs["max_lifetime"] = self._pool_recycle_seconds
        pool = ConnectionPool(**pool_kwargs)
        try:
            saver = PostgresSaver(pool)
        except Exception:
            pool.close(timeout=DEFAULT_CHECKPOINTER_CLOSE_TIMEOUT_SECONDS)
            raise
        return pool, saver

    def setup(self) -> PostgresSaver:
        """Verify or provision the isolated schema, then open the bounded runtime pool."""
        if self._saver is not None:
            return self._saver

        with self._lock:
            if self._saver is not None:
                return self._saver

            ready, missing, version = self.verify_schema_ready()
            if not ready:
                if not self._auto_setup:
                    detail = (
                        f"missing tables: {', '.join(missing)}"
                        if missing
                        else (
                            f"schema version {version} < expected "
                            f"{EXPECTED_CHECKPOINT_MIGRATION_VERSION}"
                        )
                    )
                    raise RuntimeError(
                        f"LangGraph checkpoint schema '{self.schema_name}' is not provisioned "
                        f"({detail}). Run 'python scripts/setup_checkpointer.py' with a "
                        "migration-privileged DB role before starting the application."
                    )
                self._provision_schema()

            pool, saver = self._open_runtime_pool()
            self._pool = pool
            self._saver = saver
            return saver

    @property
    def saver(self) -> PostgresSaver:
        """Return the initialized synchronous `PostgresSaver` instance."""
        if self._saver is None:
            raise RuntimeError(
                "PostgresCheckpointerManager.setup() must be called before accessing saver."
            )
        return self._saver

    @property
    def async_saver(self) -> AsyncBridgeCheckpointer:
        """Return a thread-offloaded async checkpointer compatible with `graph.ainvoke()`."""
        return AsyncBridgeCheckpointer(self.saver)

    def build_owned_thread_config(
        self,
        session: Session,
        *,
        user_id: UUID,
        conversation_id: UUID,
        now: datetime | None = None,
    ) -> dict[str, dict[str, str]]:
        """Verify conversation ownership and expiry BEFORE returning a LangGraph `thread_id` config."""
        conversation = get_owned_conversation(
            session,
            conversation_id=conversation_id,
            user_id=user_id,
            require_unexpired=True,
            now=now,
        )
        return {"configurable": {"thread_id": str(conversation.conversation_id)}}

    async def run_in_thread(self, fn: Callable[[], T]) -> T:
        """Execute a synchronous graph/checkpointer call off the async event loop."""
        return await anyio.to_thread.run_sync(fn)

    def close(self, *, timeout: float = DEFAULT_CHECKPOINTER_CLOSE_TIMEOUT_SECONDS) -> None:
        """Close the underlying connection pool cleanly with a bounded shutdown timeout."""
        with self._lock:
            pool = self._pool
            self._pool = None
            self._saver = None
        if pool is not None:
            pool.close(timeout=timeout)

    def __enter__(self) -> PostgresCheckpointerManager:
        self.setup()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
