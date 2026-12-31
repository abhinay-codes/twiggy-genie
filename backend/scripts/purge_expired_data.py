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

from sqlalchemy import and_, delete, exists, func, or_, select, text
from sqlalchemy.orm import Session

# Ensure `backend/` is importable when run directly as a script.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.agent.config import validate_schema_name
from app.core.config import get_settings
from app.core.database import create_db_engine, create_session_factory
from app.models.agent import AgentConversation, AgentPendingPreview
from app.models.checkout import OrderPreview
from app.models.order import Order
from app.models.user import AuthToken

DEFAULT_BATCH_SIZE = 500
DEFAULT_RETENTION_HOURS = 24
TERMINAL_PREVIEW_STATUSES: tuple[str, ...] = ("consumed", "cancelled", "superseded")
CHECKPOINT_DATA_TABLES: tuple[str, ...] = (
    "checkpoint_writes",
    "checkpoint_blobs",
    "checkpoints",
)


@dataclass(frozen=True, slots=True)
class PurgeReport:
    """Summary counts returned by `purge_expired_data()` (no PII or secrets)."""

    dry_run: bool
    cutoff: datetime
    auth_tokens: int
    terminal_pending_previews: int
    order_previews: int
    agent_conversations: int
    checkpoint_rows: int = 0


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


def _existing_checkpoint_tables(session: Session, schema_name: str) -> list[str]:
    """Return existing LangGraph checkpoint data tables in safe deletion order."""
    bind = session.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return []
    safe_schema = validate_schema_name(schema_name)
    found: list[str] = []
    try:
        for table in CHECKPOINT_DATA_TABLES:
            reg = session.scalar(
                text("SELECT to_regclass(:qualified)"),
                {"qualified": f"{safe_schema}.{table}"},
            )
            if reg is not None:
                found.append(table)
    except Exception:
        # Roll back so a failed probe never leaves the session in InFailedSqlTransaction.
        try:
            session.rollback()
        except Exception:
            pass
        return []
    return found


def _count_checkpoints_for_threads(
    session: Session,
    *,
    schema_name: str,
    tables: list[str],
    thread_ids: list[str],
) -> int:
    if not tables or not thread_ids:
        return 0
    safe_schema = validate_schema_name(schema_name)
    total = 0
    for table in tables:
        stmt = text(
            f'SELECT COUNT(*) FROM "{safe_schema}"."{table}" WHERE thread_id = ANY(:thread_ids)'
        )
        total += int(session.scalar(stmt, {"thread_ids": thread_ids}) or 0)
    return total


def _delete_checkpoints_for_threads(
    session: Session,
    *,
    schema_name: str,
    tables: list[str],
    thread_ids: list[str],
) -> int:
    if not tables or not thread_ids:
        return 0
    safe_schema = validate_schema_name(schema_name)
    total = 0
    for table in tables:
        stmt = text(
            f'DELETE FROM "{safe_schema}"."{table}" WHERE thread_id = ANY(:thread_ids)'
        )
        result = session.execute(stmt, {"thread_ids": thread_ids})
        total += int(result.rowcount or 0)
    return total


def _purge_conversations_and_checkpoints(
    session: Session,
    *,
    condition,
    batch_size: int,
    checkpoint_schema: str,
    checkpoint_tables: list[str],
) -> tuple[int, int]:
    """Delete checkpoints for each expired conversation batch strictly before the conversation row."""
    convs_deleted = 0
    ckpts_deleted = 0
    while True:
        ids = list(
            session.scalars(
                select(AgentConversation.conversation_id).where(condition).limit(batch_size)
            ).all()
        )
        if not ids:
            break
        thread_ids = [str(cid) for cid in ids]
        if checkpoint_tables:
            ckpts_deleted += _delete_checkpoints_for_threads(
                session,
                schema_name=checkpoint_schema,
                tables=checkpoint_tables,
                thread_ids=thread_ids,
            )
        result = session.execute(
            delete(AgentConversation).where(AgentConversation.conversation_id.in_(ids))
        )
        session.commit()
        deleted = int(result.rowcount or 0)
        convs_deleted += deleted
        if deleted == 0:
            break
    return convs_deleted, ckpts_deleted


def _prune_orphaned_checkpoints(
    session: Session,
    *,
    execute: bool,
    schema_name: str,
    tables: list[str],
    batch_size: int,
) -> int:
    """Optionally count or delete checkpoint thread_ids with no matching agent_conversations row."""
    if not tables:
        return 0
    safe_schema = validate_schema_name(schema_name)
    total = 0
    for table in tables:
        if not execute:
            stmt = text(
                f'SELECT COUNT(*) FROM "{safe_schema}"."{table}" c '
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM agent_conversations a "
                "  WHERE a.conversation_id::text = c.thread_id"
                ")"
            )
            total += int(session.scalar(stmt) or 0)
            continue

        while True:
            select_stmt = text(
                f'SELECT DISTINCT c.thread_id FROM "{safe_schema}"."{table}" c '
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM agent_conversations a "
                "  WHERE a.conversation_id::text = c.thread_id"
                ") "
                "LIMIT :batch_size"
            )
            orphan_ids = list(
                session.scalars(select_stmt, {"batch_size": batch_size}).all()
            )
            if not orphan_ids:
                break
            del_stmt = text(
                f'DELETE FROM "{safe_schema}"."{table}" WHERE thread_id = ANY(:thread_ids)'
            )
            res = session.execute(del_stmt, {"thread_ids": orphan_ids})
            session.commit()
            deleted = int(res.rowcount or 0)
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
    checkpoint_schema: str | None = None,
    prune_orphaned_checkpoints: bool = False,
    now: datetime | None = None,
) -> PurgeReport:
    """Count or delete expired non-financial records in bounded, idempotent batches."""
    if batch_size < 1 or batch_size > 10_000:
        raise ValueError("batch_size must be between 1 and 10000.")
    if retention_hours < 0:
        raise ValueError("retention_hours must be non-negative.")

    check_time = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    cutoff = check_time - timedelta(hours=retention_hours)
    safe_schema = validate_schema_name(
        checkpoint_schema
        if checkpoint_schema is not None
        else get_settings().agent_checkpoint_schema
    )
    checkpoint_tables = _existing_checkpoint_tables(session, safe_schema)
    conv_cond = _agent_conversation_filter(cutoff, check_time)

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
                select(func.count(AgentConversation.conversation_id)).where(conv_cond)
            )
            or 0
        )
        ckpt_count = 0
        if checkpoint_tables and conv_count > 0:
            eligible_ids = [
                str(cid)
                for cid in session.scalars(
                    select(AgentConversation.conversation_id).where(conv_cond)
                ).all()
            ]
            ckpt_count = _count_checkpoints_for_threads(
                session,
                schema_name=safe_schema,
                tables=checkpoint_tables,
                thread_ids=eligible_ids,
            )
        if prune_orphaned_checkpoints and checkpoint_tables:
            ckpt_count += _prune_orphaned_checkpoints(
                session,
                execute=False,
                schema_name=safe_schema,
                tables=checkpoint_tables,
                batch_size=batch_size,
            )
        return PurgeReport(
            dry_run=True,
            cutoff=cutoff,
            auth_tokens=tok_count,
            terminal_pending_previews=ap_count,
            order_previews=op_count,
            agent_conversations=conv_count,
            checkpoint_rows=ckpt_count,
        )

    # Order matters: terminal vault rows first so unreferenced order_previews can follow,
    # then checkpoint rows for expired conversations strictly before deleting conversation rows.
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
    conv_deleted, ckpt_deleted = _purge_conversations_and_checkpoints(
        session,
        condition=conv_cond,
        batch_size=batch_size,
        checkpoint_schema=safe_schema,
        checkpoint_tables=checkpoint_tables,
    )
    if prune_orphaned_checkpoints and checkpoint_tables:
        ckpt_deleted += _prune_orphaned_checkpoints(
            session,
            execute=True,
            schema_name=safe_schema,
            tables=checkpoint_tables,
            batch_size=batch_size,
        )
    return PurgeReport(
        dry_run=False,
        cutoff=cutoff,
        auth_tokens=tok_deleted,
        terminal_pending_previews=ap_deleted,
        order_previews=op_deleted,
        agent_conversations=conv_deleted,
        checkpoint_rows=ckpt_deleted,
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
    parser.add_argument(
        "--checkpoint-schema",
        default=None,
        help="Override AGENT_CHECKPOINT_SCHEMA for checkpoint retention cleanup.",
    )
    parser.add_argument(
        "--prune-orphaned-checkpoints",
        action="store_true",
        default=False,
        help="Also count/delete checkpoint thread_ids with no matching agent_conversations row.",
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
                checkpoint_schema=args.checkpoint_schema,
                prune_orphaned_checkpoints=args.prune_orphaned_checkpoints,
            )
    finally:
        engine.dispose()

    label = "EXECUTE" if not report.dry_run else "DRY-RUN"
    print(
        f"[{label}] db={db_name} cutoff={report.cutoff.isoformat()} "
        f"auth_tokens={report.auth_tokens} "
        f"terminal_pending_previews={report.terminal_pending_previews} "
        f"order_previews={report.order_previews} "
        f"agent_conversations={report.agent_conversations} "
        f"checkpoint_rows={report.checkpoint_rows}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
