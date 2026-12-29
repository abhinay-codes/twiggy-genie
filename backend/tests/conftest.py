"""Shared Pytest fixtures and safety guards for Twiggy Genie backend tests."""

from __future__ import annotations

import os
from collections.abc import Generator
from urllib.parse import urlparse

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.orm import Session

# Provide a dummy non-connecting URL so unit tests can import `app.main` safely
# even when no local `.env` exists. Live DB tests strictly require `TEST_DATABASE_URL`.
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit_placeholder",
)
os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("ENABLE_EVAL_TOKEN_ENDPOINT", "true")
os.environ.setdefault("ENABLE_LEGACY_PROFILE_CREATE", "true")

from app.core.database import create_db_engine, create_session_factory  # noqa: E402


def _parse_url_safely(raw_url: str, *, label: str) -> URL:
    """Parse a SQLAlchemy URL without ever leaking credentials in errors."""
    try:
        return make_url(raw_url)
    except Exception:
        raise RuntimeError(
            f"Invalid {label} format; refusing to run migrations."
        ) from None


def _extract_required_target(url: URL, *, label: str) -> tuple[str, int, str]:
    """Extract required `(host, port, database)` without inspecting or logging credentials."""
    host = (url.host or "").strip().lower()
    if not host:
        raise RuntimeError(
            f"{label} is missing a required hostname; refusing to run migrations."
        )
    if url.port is None:
        raise RuntimeError(
            f"{label} is missing a required explicit port; refusing to run migrations."
        )
    database = (url.database or "").strip()
    if not database:
        raise RuntimeError(
            f"{label} is missing a required database name; refusing to run migrations."
        )
    if not database.endswith("_test"):
        raise RuntimeError(
            f"{label} must target a database whose name ends with '_test'; "
            "refusing to run migrations."
        )
    return host, int(url.port), database


def _resolve_safe_migration_database_url(
    test_database_url: str,
    migration_database_url: str | None = None,
) -> str:
    """Resolve and strictly validate the Alembic migration URL against `test_database_url`.

    - Falls back to `test_database_url` when `TEST_MIGRATION_DATABASE_URL` is unset/blank.
    - When present, verifies exact `(host, port, database)` match and `*_test` suffix.
    - Never compares, prints, or exposes usernames, passwords, or full URLs.
    """
    raw_migration = (
        migration_database_url
        if migration_database_url is not None
        else os.environ.get("TEST_MIGRATION_DATABASE_URL")
    )
    if not raw_migration or not raw_migration.strip():
        return test_database_url

    test_target = _extract_required_target(
        _parse_url_safely(test_database_url, label="TEST_DATABASE_URL"),
        label="TEST_DATABASE_URL",
    )
    migration_target = _extract_required_target(
        _parse_url_safely(raw_migration.strip(), label="TEST_MIGRATION_DATABASE_URL"),
        label="TEST_MIGRATION_DATABASE_URL",
    )
    if migration_target != test_target:
        mismatches: list[str] = []
        if migration_target[0] != test_target[0]:
            mismatches.append("host")
        if migration_target[1] != test_target[1]:
            mismatches.append("port")
        if migration_target[2] != test_target[2]:
            mismatches.append("database")
        raise RuntimeError(
            "TEST_MIGRATION_DATABASE_URL target mismatch with TEST_DATABASE_URL "
            f"({', '.join(mismatches)}); refusing to run migrations."
        )
    return raw_migration.strip()


def _get_safe_test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set; skipping live PostgreSQL test.")
    db_name = urlparse(url).path.lstrip("/")
    if not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run destructive tests against non-test database {db_name!r}. "
            "TEST_DATABASE_URL database name must end with '_test'."
        )
    return url


@pytest.fixture(scope="session")
def test_database_url() -> str:
    return _get_safe_test_database_url()


@pytest.fixture(scope="session")
def test_engine(test_database_url: str) -> Generator[Engine, None, None]:
    engine = create_db_engine(test_database_url, pool_size=2, max_overflow=2)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"PostgreSQL test database unreachable: {exc}")

    # Run real Alembic migrations up to head against the isolated test database,
    # optionally using the validated database-owner TEST_MIGRATION_DATABASE_URL.
    migration_url = _resolve_safe_migration_database_url(test_database_url)
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.cmd_opts = type(
        "CmdOpts", (), {"x": [f"db_url={migration_url}"]}
    )()
    command.upgrade(alembic_cfg, "head")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="function")
def db_session(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide a session wrapped in a rolled-back transaction for test isolation."""
    connection = test_engine.connect()
    transaction = connection.begin()
    session_factory = create_session_factory(test_engine)
    session = session_factory(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()
