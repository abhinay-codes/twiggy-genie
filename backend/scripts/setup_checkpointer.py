"""Idempotent deploy-time provisioning and verification for LangGraph checkpoints.

Run this BEFORE starting production API containers when `CHECKPOINTER_AUTO_SETUP=false`
so the runtime application DB role never needs schema/table DDL or superuser privileges.

Safety guarantees:
- Never prints database URLs, usernames, passwords, or credentials.
- Never modifies business tables or existing role grants.
- Supports `--verify-only` (strictly read-only check).

Recommended minimal runtime grants (apply manually as DB owner after provisioning):
    GRANT USAGE ON SCHEMA <schema> TO <runtime_role>;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA <schema> TO <runtime_role>;
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.agent.config import validate_schema_name
from app.agent.persistence import (
    EXPECTED_CHECKPOINT_MIGRATION_VERSION,
    REQUIRED_CHECKPOINT_TABLES,
    PostgresCheckpointerManager,
)
from app.core.config import get_settings


def _resolve_db_url(url_env: str) -> str:
    env_val = os.environ.get(url_env)
    if env_val and env_val.strip():
        return env_val.strip()
    if url_env != "DATABASE_URL":
        raise RuntimeError(f"Environment variable '{url_env}' is not set or empty.")
    return get_settings().database_url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision or verify the isolated LangGraph PostgreSQL checkpoint schema."
    )
    parser.add_argument(
        "--schema",
        default=None,
        help="Override AGENT_CHECKPOINT_SCHEMA (lowercase PostgreSQL identifier).",
    )
    parser.add_argument(
        "--url-env",
        default="DATABASE_URL",
        help=(
            "Name of env var holding the PostgreSQL URL (e.g. MIGRATION_DATABASE_URL). "
            "Defaults to DATABASE_URL."
        ),
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        default=False,
        help="Read-only check: verify tables and migration version without running DDL.",
    )
    args = parser.parse_args(argv)

    database_url = _resolve_db_url(args.url_env)
    schema_name = validate_schema_name(
        args.schema if args.schema is not None else get_settings().agent_checkpoint_schema
    )

    manager = PostgresCheckpointerManager(
        database_url=database_url,
        schema_name=schema_name,
        min_size=1,
        max_size=1,
        auto_setup=not args.verify_only,
    )
    try:
        if args.verify_only:
            ready, missing, version = manager.verify_schema_ready()
            if ready:
                print(
                    f"[OK] schema={schema_name} tables={len(REQUIRED_CHECKPOINT_TABLES)} "
                    f"version={version} expected={EXPECTED_CHECKPOINT_MIGRATION_VERSION}"
                )
                return 0
            detail = (
                f"missing={','.join(missing)}"
                if missing
                else f"version={version} expected={EXPECTED_CHECKPOINT_MIGRATION_VERSION}"
            )
            print(f"[NOT_READY] schema={schema_name} {detail}")
            return 1

        manager.setup()
        ready, missing, version = manager.verify_schema_ready()
        if not ready:
            detail = (
                f"missing={','.join(missing)}"
                if missing
                else f"version={version} expected={EXPECTED_CHECKPOINT_MIGRATION_VERSION}"
            )
            print(f"[ERROR] schema={schema_name} verification failed after setup ({detail})")
            return 1
        print(
            f"[PROVISIONED] schema={schema_name} tables={len(REQUIRED_CHECKPOINT_TABLES)} "
            f"version={version} expected={EXPECTED_CHECKPOINT_MIGRATION_VERSION}"
        )
        return 0
    finally:
        manager.close()


if __name__ == "__main__":
    raise SystemExit(main())
