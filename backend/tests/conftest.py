"""Shared Pytest fixtures and safety guards for Twiggy Genie backend tests."""

from __future__ import annotations

import os
from collections.abc import Generator
from urllib.parse import urlparse

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

# Provide a dummy non-connecting URL so unit tests can import `app.main` safely
# even when no local `.env` exists. Live DB tests strictly require `TEST_DATABASE_URL`.
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit_placeholder",
)
os.environ.setdefault("APP_ENV", "testing")

from app.core.database import create_db_engine, create_session_factory  # noqa: E402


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

    # Run real Alembic migrations up to head against the isolated test database.
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.cmd_opts = type(
        "CmdOpts", (), {"x": [f"db_url={test_database_url}"]}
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
