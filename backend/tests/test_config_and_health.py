"""Tests for Pydantic Settings configuration, DB session lifecycle, and health probes."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import check_database_connection, get_db, get_engine, get_session_factory
from app.main import app, create_app


def test_settings_loads_expected_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_NAME", "Twiggy Test API")
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("DB_POOL_SIZE", "7")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "12")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "15")
    monkeypatch.setenv("DB_POOL_RECYCLE", "900")

    settings = Settings(_env_file=None)
    assert settings.app_name == "Twiggy Test API"
    assert settings.app_env == "testing"
    assert settings.debug is False
    assert settings.db_pool_size == 7
    assert settings.db_max_overflow == 12
    assert settings.db_pool_timeout == 15
    assert settings.db_pool_recycle == 900


def test_settings_rejects_empty_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "   ")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_settings_rejects_invalid_pool_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("DB_POOL_SIZE", "0")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_health_endpoint_liveness() -> None:
    get_settings.cache_clear()
    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert "service" in payload
    assert "environment" in payload


def test_ready_endpoint_returns_200_when_db_ok() -> None:
    def _fake_db() -> Generator[None, None, None]:
        yield None

    application = create_app()
    application.dependency_overrides[get_db] = _fake_db
    with patch("app.main.check_database_connection", return_value=True):
        client = TestClient(application)
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_ready_endpoint_returns_503_without_leaking_secrets() -> None:
    def _fake_db() -> Generator[None, None, None]:
        yield None

    application = create_app()
    application.dependency_overrides[get_db] = _fake_db
    with patch("app.main.check_database_connection", return_value=False):
        client = TestClient(application)
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "database": "unavailable"}
    assert "password" not in response.text.lower()
    assert "traceback" not in response.text.lower()


@pytest.mark.db
def test_db_engine_session_and_live_readiness(
    test_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", test_database_url)
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    gen = get_db()
    session = next(gen)
    try:
        assert isinstance(session, Session)
        assert check_database_connection(session) is True
    finally:
        with pytest.raises(StopIteration):
            next(gen)

    client = TestClient(app)
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}

    get_engine().dispose()
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
