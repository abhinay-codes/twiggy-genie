"""Bounded, idempotent retention cleanup script for expired Twiggy Genie records (GAP-004).

Safety guarantees:
- Defaults to `--dry-run` (reports eligible counts without deleting anything).
- Deletes occur ONLY when `--execute` is explicitly supplied.
- Refuses to run against non-`*_test` databases unless `--allow-non-test` is passed.
- Processes deletes in bounded batches (`--batch-size`, default 500) to avoid long locks.
- NEVER modifies `orders`, `order_items`, `carts`, `cart_items`, `users`,
  `user_profiles`, `restaurants`, or `dishes`.
- NEVER deletes `available`, `leased`, or `reconciliation_required` vault rows,
  referenced `order_previews`, or conversations with active turn locks / active vault rows.
- Never prints database URLs, credentials, emails, or tokens.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
from urllib.parse import urlparse

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.orm import Session

# Ensure `backend/` is importable when run directly as a script.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import get_settings
from app.core.database import create_db_engine, create_session_factory
from app.models.agent import AgentConversation, AgentPendingPreview
from app.models.checkout import OrderPreview
from app.models.order import Order
from app.models.user import AuthToken

DEFAULT_BATCH_SIZE = 500
DEFAULT_RETENTION_HOURS = 24
TERMINAL_PREVIEW_STATUSES: tuple[str, ...] = ("consumed", "cancelled", "superseded")


@dataclass(frozen=True, slots=True)
class PurgeReport:
    """Summary counts returned by `purge_expired_data()` (no PII or secrets)."""

    dry_run: bool
    cutoff: datetime
    auth_tokens: int
    terminal_pending_previews: int
    order_previews: int
    agent_conversations: int


def _validate_database_target(database_url: str, *, allow_non_test: bool) -> str:
    parsed = urlparse(database_url)
    db_name = parsed.path.lstrip("/")
    if not db_name:
        raise RuntimeError("Could not determine target database name from DATABASE_URL.")
    if not db_name.endswith("_test") and not allow_non_test:
        raise RuntimeError(
            f"Refusing to run against non-test database '{db_name}' without --allow-non-test."
        )
    return db_name


def _auth_token_filter(cutoff: datetime):
    return or_(
        AuthToken.expires_at < cutoff,
        and_(AuthToken.revoked_at.is_not(None), AuthToken.revoked_at < cutoff),
    )


def _terminal_pending_preview_filter(cutoff: datetime):
    return and_(
        AgentPendingPreview.status.in_(TERMINAL_PREVIEW_STATUSES),
        AgentPendingPreview.expires_at < cutoff,
    )


def _order_preview_filter(cutoff: datetime):
    return and_(
        OrderPreview.expires_at < cutoff,
        ~exists(
            select(Order.id).where(
                Order.preview_id == OrderPreview.id
            )
        ),
        ~exists(
            select(AgentPendingPreview.id).where(
                AgentPendingPreview.preview_id == OrderPreview.id,
                ~and_(
                    AgentPendingPreview.status.in_(
                        TERMINAL_PREVIEW_STATUSES
                    ),
                    AgentPendingPreview.expires_at < cutoff,
                ),
            )
        ),
    )

def _agent_conversation_filter(cutoff: datetime, now: datetime):
    active_vault_exists = exists(
        select(AgentPendingPreview.id).where(
            AgentPendingPreview.conversation_id == AgentConversation.conversation_id,
            AgentPendingPreview.status.in_(
                ("available", "leased", "reconciliation_required")
            ),
        )
    )
    return and_(
        AgentConversation.expires_at < cutoff,
        or_(
            AgentConversation.active_turn_expires_at.is_(None),
            AgentConversation.active_turn_expires_at <= now,
        ),
        ~active_vault_exists,
    )


def _delete_in_batches(
    session: Session,
    *,
    model: type,
    pk_col,
    condition,
    batch_size: int,
) -> int:
    total = 0
    while True:
        ids = list(
            session.scalars(select(pk_col).where(condition).limit(batch_size)).all()
        )
        if not ids:
            break
        result = session.execute(delete(model).where(pk_col.in_(ids)))
        session.commit()
        deleted = int(result.rowcount or 0)
        total += deleted
        if deleted == 0:
            break
    return total


def purge_expired_data(
    session: Session,
    *,
    execute: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    retention_hours: int = DEFAULT_RETENTION_HOURS,
    now: datetime | None = None,
) -> PurgeReport:
    """Count or delete expired non-financial records in bounded, idempotent batches."""
    if batch_size < 1 or batch_size > 10_000:
        raise ValueError("batch_size must be between 1 and 10000.")
    if retention_hours < 0:
        raise ValueError("retention_hours must be non-negative.")

    check_time = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    cutoff = check_time - timedelta(hours=retention_hours)

    if not execute:
        tok_count = int(
            session.scalar(
                select(func.count(AuthToken.id)).where(_auth_token_filter(cutoff))
            )
            or 0
        )
        ap_count = int(
            session.scalar(
                select(func.count(AgentPendingPreview.id)).where(
                    _terminal_pending_preview_filter(cutoff)
                )
            )
            or 0
        )
        op_count = int(
            session.scalar(
                select(func.count(OrderPreview.id)).where(_order_preview_filter(cutoff))
            )
            or 0
        )
        conv_count = int(
            session.scalar(
                select(func.count(AgentConversation.conversation_id)).where(
                    _agent_conversation_filter(cutoff, check_time)
                )
            )
            or 0
        )
        return PurgeReport(
            dry_run=True,
            cutoff=cutoff,
            auth_tokens=tok_count,
            terminal_pending_previews=ap_count,
            order_previews=op_count,
            agent_conversations=conv_count,
        )

    # Order matters: terminal vault rows first so unreferenced order_previews can follow.
    tok_deleted = _delete_in_batches(
        session,
        model=AuthToken,
        pk_col=AuthToken.id,
        condition=_auth_token_filter(cutoff),
        batch_size=batch_size,
    )
    ap_deleted = _delete_in_batches(
        session,
        model=AgentPendingPreview,
        pk_col=AgentPendingPreview.id,
        condition=_terminal_pending_preview_filter(cutoff),
        batch_size=batch_size,
    )
    op_deleted = _delete_in_batches(
        session,
        model=OrderPreview,
        pk_col=OrderPreview.id,
        condition=_order_preview_filter(cutoff),
        batch_size=batch_size,
    )
    conv_deleted = _delete_in_batches(
        session,
        model=AgentConversation,
        pk_col=AgentConversation.conversation_id,
        condition=_agent_conversation_filter(cutoff, check_time),
        batch_size=batch_size,
    )
    return PurgeReport(
        dry_run=False,
        cutoff=cutoff,
        auth_tokens=tok_deleted,
        terminal_pending_previews=ap_deleted,
        order_previews=op_deleted,
        agent_conversations=conv_deleted,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Safely purge expired tokens, terminal previews, and expired conversations."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Report eligible row counts without deleting (default).",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Explicitly execute bounded batch deletes.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Maximum rows deleted per batch (default: {DEFAULT_BATCH_SIZE}).",
    )
    parser.add_argument(
        "--retention-hours",
        type=int,
        default=DEFAULT_RETENTION_HOURS,
        help=f"Grace period in hours past expiry/revocation (default: {DEFAULT_RETENTION_HOURS}).",
    )
    parser.add_argument(
        "--allow-non-test",
        action="store_true",
        default=False,
        help="Required to run against a database whose name does not end with '_test'.",
    )
    args = parser.parse_args(argv)

    database_url = get_settings().database_url
    db_name = _validate_database_target(
        database_url, allow_non_test=args.allow_non_test
    )
    engine = create_db_engine(database_url=database_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as session:
            report = purge_expired_data(
                session,
                execute=args.execute,
                batch_size=args.batch_size,
                retention_hours=args.retention_hours,
            )
    finally:
        engine.dispose()

    label = "EXECUTE" if not report.dry_run else "DRY-RUN"
    print(
        f"[{label}] db={db_name} cutoff={report.cutoff.isoformat()} "
        f"auth_tokens={report.auth_tokens} "
        f"terminal_pending_previews={report.terminal_pending_previews} "
        f"order_previews={report.order_previews} "
        f"agent_conversations={report.agent_conversations}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
