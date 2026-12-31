"""Focused unit & static tests for F8.4: checkpointer least-privilege, pool timeouts, retention & backup scripts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import yaml

from app.agent.persistence import (
    DEFAULT_CHECKPOINTER_CLOSE_TIMEOUT_SECONDS,
    EXPECTED_CHECKPOINT_MIGRATION_VERSION,
    REQUIRED_CHECKPOINT_TABLES,
    PostgresCheckpointerManager,
)
from app.core.config import Settings
from scripts import purge_expired_data as purge_mod
from scripts import setup_checkpointer as setup_mod

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit",
    )
    for key, val in env.items():
        monkeypatch.setenv(key, val)
    return Settings(_env_file=None)


# ---------------------------------------------------------------------------
# 1. Checkpointer auto-setup gate defaults & overrides
# ---------------------------------------------------------------------------


def test_checkpointer_auto_setup_defaults_fail_closed_in_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CHECKPOINTER_AUTO_SETUP", raising=False)
    assert _make_settings(monkeypatch, APP_ENV="development").checkpointer_auto_setup_enabled is True
    assert _make_settings(monkeypatch, APP_ENV="testing").checkpointer_auto_setup_enabled is True
    assert _make_settings(monkeypatch, APP_ENV="staging").checkpointer_auto_setup_enabled is False
    assert _make_settings(monkeypatch, APP_ENV="production").checkpointer_auto_setup_enabled is False

    assert (
        _make_settings(
            monkeypatch,
            APP_ENV="production",
            CHECKPOINTER_AUTO_SETUP="true",
        ).checkpointer_auto_setup_enabled
        is True
    )
    assert (
        _make_settings(
            monkeypatch,
            APP_ENV="development",
            CHECKPOINTER_AUTO_SETUP="false",
        ).checkpointer_auto_setup_enabled
        is False
    )


# ---------------------------------------------------------------------------
# 2. Checkpointer runtime pool timeouts, lifecycle & least-privilege setup
# ---------------------------------------------------------------------------


def test_checkpointer_pool_timeouts_and_bounded_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DB_CONNECT_TIMEOUT_SECONDS", "7")
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "12000")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "19")
    monkeypatch.setenv("DB_POOL_RECYCLE", "900")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        mgr = PostgresCheckpointerManager(
            database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test",
            schema_name="langgraph_checkpoints",
            min_size=1,
            max_size=3,
            auto_setup=False,
        )
        conn_kw = mgr._runtime_conn_kwargs()
        assert conn_kw["connect_timeout"] == 7
        assert "statement_timeout=12000" in conn_kw["options"]
        assert "search_path=langgraph_checkpoints,public" in conn_kw["options"]
        assert mgr._pool_timeout_seconds == 19.0
        assert mgr._pool_recycle_seconds == 900.0

        fake_pool = MagicMock()
        fake_saver = MagicMock()
        with (
            patch("app.agent.persistence.ConnectionPool", return_value=fake_pool) as pool_cls,
            patch("app.agent.persistence.PostgresSaver", return_value=fake_saver),
        ):
            mgr._open_runtime_pool()
            call_kw = pool_cls.call_args.kwargs
            assert call_kw["min_size"] == 1
            assert call_kw["max_size"] == 3
            assert call_kw["timeout"] == 19.0
            assert call_kw["max_lifetime"] == 900.0
            assert call_kw["kwargs"]["connect_timeout"] == 7

        # close() passes bounded timeout and is idempotent
        mgr._pool = fake_pool
        mgr._saver = fake_saver
        mgr.close()
        fake_pool.close.assert_called_once_with(
            timeout=DEFAULT_CHECKPOINTER_CLOSE_TIMEOUT_SECONDS
        )
        mgr.close()
        assert fake_pool.close.call_count == 1
    finally:
        get_settings.cache_clear()


def test_checkpointer_setup_skips_ddl_when_ready_and_fails_closed_when_missing() -> None:
    fake_pool = MagicMock()
    fake_saver = MagicMock()

    # Case 1: Schema already provisioned -> zero DDL even with auto_setup=False
    mgr_ready = PostgresCheckpointerManager(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test",
        auto_setup=False,
    )
    with (
        patch.object(
            mgr_ready,
            "verify_schema_ready",
            return_value=(True, [], EXPECTED_CHECKPOINT_MIGRATION_VERSION),
        ),
        patch.object(mgr_ready, "_provision_schema") as prov,
        patch.object(mgr_ready, "_open_runtime_pool", return_value=(fake_pool, fake_saver)),
    ):
        assert mgr_ready.setup() is fake_saver
        prov.assert_not_called()

    # Case 2: Schema missing + auto_setup=False -> fails closed without DDL
    mgr_missing = PostgresCheckpointerManager(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test",
        auto_setup=False,
    )
    with (
        patch.object(
            mgr_missing,
            "verify_schema_ready",
            return_value=(False, ["checkpoints"], None),
        ),
        patch.object(mgr_missing, "_provision_schema") as prov,
    ):
        with pytest.raises(RuntimeError, match="setup_checkpointer.py"):
            mgr_missing.setup()
        prov.assert_not_called()

    # Case 3: Schema missing + auto_setup=True -> provisions once then opens runtime pool
    mgr_auto = PostgresCheckpointerManager(
        database_url="postgresql+psycopg://u:p@127.0.0.1:5433/twiggy_genie_test",
        auto_setup=True,
    )
    with (
        patch.object(
            mgr_auto,
            "verify_schema_ready",
            return_value=(False, list(REQUIRED_CHECKPOINT_TABLES), None),
        ),
        patch.object(mgr_auto, "_provision_schema") as prov,
        patch.object(mgr_auto, "_open_runtime_pool", return_value=(fake_pool, fake_saver)),
    ):
        assert mgr_auto.setup() is fake_saver
        prov.assert_called_once()


# ---------------------------------------------------------------------------
# 3. Provisioning script CLI (--verify-only & secret-free output)
# ---------------------------------------------------------------------------


def test_setup_checkpointer_cli_verify_only_and_no_secret_leak(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_dsn = "postgresql+psycopg://owner:SUPER_SECRET_PW@127.0.0.1:5433/twiggy_genie_test"
    monkeypatch.setenv("MIGRATION_DATABASE_URL", secret_dsn)

    fake_mgr = MagicMock()
    fake_mgr.verify_schema_ready.return_value = (True, [], EXPECTED_CHECKPOINT_MIGRATION_VERSION)
    with patch.object(setup_mod, "PostgresCheckpointerManager", return_value=fake_mgr):
        rc = setup_mod.main(["--url-env", "MIGRATION_DATABASE_URL", "--verify-only"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[OK]" in out
    assert "SUPER_SECRET_PW" not in out
    fake_mgr.setup.assert_not_called()
    fake_mgr.close.assert_called_once()

    fake_mgr.reset_mock()
    fake_mgr.verify_schema_ready.return_value = (False, ["checkpoints"], None)
    with patch.object(setup_mod, "PostgresCheckpointerManager", return_value=fake_mgr):
        rc_not_ready = setup_mod.main(["--url-env", "MIGRATION_DATABASE_URL", "--verify-only"])
    assert rc_not_ready == 1
    out2 = capsys.readouterr().out
    assert "[NOT_READY]" in out2
    assert "SUPER_SECRET_PW" not in out2


# ---------------------------------------------------------------------------
# 4. Retention cleanup: checkpoint deletion order & backward compatibility
# ---------------------------------------------------------------------------


def test_purge_report_defaults_and_checkpoint_delete_order() -> None:
    now = datetime.now(UTC)
    report = purge_mod.PurgeReport(
        dry_run=True,
        cutoff=now - timedelta(hours=24),
        auth_tokens=0,
        terminal_pending_previews=0,
        order_previews=0,
        agent_conversations=0,
    )
    assert report.checkpoint_rows == 0

    conv_id = uuid4()
    events: list[str] = []

    fake_session = MagicMock()
    # First batch returns [conv_id], second batch returns []
    scalars_first = MagicMock()
    scalars_first.all.return_value = [conv_id]
    scalars_second = MagicMock()
    scalars_second.all.return_value = []
    fake_session.scalars.side_effect = [scalars_first, scalars_second]

    def _fake_execute(stmt, _params=None):
        sql_str = str(stmt)
        if "checkpoint_" in sql_str or "checkpoints" in sql_str:
            events.append("delete_checkpoints")
            res = MagicMock()
            res.rowcount = 2
            return res
        events.append("delete_conversations")
        res = MagicMock()
        res.rowcount = 1
        return res

    fake_session.execute.side_effect = _fake_execute
    convs_del, ckpts_del = purge_mod._purge_conversations_and_checkpoints(
        fake_session,
        condition=True,
        batch_size=10,
        checkpoint_schema="langgraph_checkpoints",
        checkpoint_tables=["checkpoint_writes", "checkpoint_blobs", "checkpoints"],
    )
    assert convs_del == 1
    assert ckpts_del == 6
    # Checkpoints MUST be deleted strictly before the conversation row.
    assert events == [
        "delete_checkpoints",
        "delete_checkpoints",
        "delete_checkpoints",
        "delete_conversations",
    ]
    fake_session.commit.assert_called_once()


# ---------------------------------------------------------------------------
# 5. Backup/restore scripts & Compose static hygiene
# ---------------------------------------------------------------------------


def test_backup_restore_scripts_and_compose_auto_setup_gate() -> None:
    backup = (REPO_ROOT / "deploy" / "scripts" / "backup_postgres.sh").read_text(encoding="utf-8")
    restore = (REPO_ROOT / "deploy" / "scripts" / "verify_restore_postgres.sh").read_text(
        encoding="utf-8"
    )

    assert backup.startswith("#!/bin/sh")
    assert "set -eu" in backup
    assert "pg_dump --format=custom" in backup
    assert "BACKUP_REQUIRE_ENCRYPTION" in backup
    assert 'CHECK_DIR="$(cd "${BACKUP_DIR}" && pwd -P)"' in backup
    assert '(cd "${OUT_DIR}" && sha256sum "${OUT_BASE}" > "${OUT_BASE}.sha256")' in backup
    assert "trap cleanup EXIT" in backup
    assert "PGPASSWORD=" not in backup

    assert restore.startswith("#!/bin/sh")
    assert "set -eu" in restore
    assert "*_restore_test)" in restore
    assert "pg_restore" in restore
    assert "Invalid CHECKPOINT_SCHEMA identifier" in restore
    assert '(cd "${B_DIR}" && sha256sum -c "${B_BASE}.sha256")' in restore
    assert "PGPASSWORD=" not in restore

    prod = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    b_env = prod["services"]["backend"]["environment"]
    assert b_env["CHECKPOINTER_AUTO_SETUP"] == "${CHECKPOINTER_AUTO_SETUP:-false}"


def test_postgres_url_normalization_selects_psycopg3_and_preserves_ssl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent.config import to_psycopg_dsn
    from app.core.config import normalize_database_url
    from app.core.database import create_db_engine

    # Bare Neon-style postgresql:// and legacy postgres:// rewrite to Psycopg 3 preserving query params.
    bare_pg = "postgresql://user:placeholder@ep-demo.aws.neon.tech/twiggy_genie?sslmode=require&channel_binding=require"
    legacy_pg = "postgres://user:placeholder@ep-demo.aws.neon.tech/twiggy_genie?sslmode=require"
    explicit_pg = "postgresql+psycopg://user:placeholder@127.0.0.1:5432/twiggy_genie?sslmode=require"

    norm_bare = normalize_database_url(bare_pg)
    assert norm_bare.startswith("postgresql+psycopg://")
    assert "sslmode=require&channel_binding=require" in norm_bare
    assert to_psycopg_dsn(norm_bare) == bare_pg

    norm_legacy = normalize_database_url(legacy_pg)
    assert norm_legacy.startswith("postgresql+psycopg://")
    assert "sslmode=require" in norm_legacy

    assert normalize_database_url(explicit_pg) == explicit_pg
    assert normalize_database_url("sqlite:///:memory:") == "sqlite:///:memory:"

    # Settings normalizes DATABASE_URL automatically on load.
    cfg = _make_settings(monkeypatch, DATABASE_URL=bare_pg)
    assert cfg.database_url == norm_bare

    # create_db_engine selects dialect `postgresql` + driver `psycopg` (never `psycopg2`)
    # and attaches connect/statement timeouts for both postgresql:// and postgres:// inputs.
    for raw_url in (bare_pg, legacy_pg, explicit_pg):
        eng = create_db_engine(
            raw_url,
            connect_timeout_seconds=15,
            statement_timeout_ms=25000,
        )
        try:
            assert eng.dialect.name == "postgresql"
            assert eng.dialect.driver == "psycopg"
            assert eng.url.drivername == "postgresql+psycopg"
        finally:
            eng.dispose()


def test_existing_checkpoint_tables_skips_non_pg_and_rolls_back_on_error() -> None:
    non_pg_session = MagicMock()
    non_pg_bind = MagicMock()
    non_pg_bind.dialect.name = "sqlite"
    non_pg_session.get_bind.return_value = non_pg_bind
    assert purge_mod._existing_checkpoint_tables(non_pg_session, "langgraph_checkpoints") == []
    non_pg_session.scalar.assert_not_called()

    pg_err_session = MagicMock()
    pg_bind = MagicMock()
    pg_bind.dialect.name = "postgresql"
    pg_err_session.get_bind.return_value = pg_bind
    pg_err_session.scalar.side_effect = RuntimeError("boom")
    assert purge_mod._existing_checkpoint_tables(pg_err_session, "langgraph_checkpoints") == []
    pg_err_session.rollback.assert_called_once()


def test_purge_dry_run_and_orphan_pruning_calls_are_bounded_and_safe() -> None:
    now = datetime.now(UTC)
    fake_session = MagicMock()
    fake_bind = MagicMock()
    fake_bind.dialect.name = "postgresql"
    fake_session.get_bind.return_value = fake_bind
    fake_session.scalar.side_effect = [
        "langgraph_checkpoints.checkpoint_writes",
        "langgraph_checkpoints.checkpoint_blobs",
        "langgraph_checkpoints.checkpoints",
        2,  # auth_tokens
        1,  # terminal_pending_previews
        1,  # order_previews
        0,  # agent_conversations
        3,  # orphan checkpoint_writes
        2,  # orphan checkpoint_blobs
        1,  # orphan checkpoints
    ]
    report = purge_mod.purge_expired_data(
        fake_session,
        execute=False,
        batch_size=50,
        retention_hours=24,
        checkpoint_schema="langgraph_checkpoints",
        prune_orphaned_checkpoints=True,
        now=now,
    )
    assert report.dry_run is True
    assert report.auth_tokens == 2
    assert report.terminal_pending_previews == 1
    assert report.order_previews == 1
    assert report.agent_conversations == 0
    assert report.checkpoint_rows == 6
    fake_session.execute.assert_not_called()
    fake_session.commit.assert_not_called()
