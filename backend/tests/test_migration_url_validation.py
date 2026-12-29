"""Unit tests for safe TEST_MIGRATION_DATABASE_URL validation in conftest.py."""

from __future__ import annotations

import pytest
from sqlalchemy.engine.url import URL

from tests.conftest import _resolve_safe_migration_database_url

_TEST_USER = "app_test_role"
_TEST_PW = "UNIT_TEST_ONLY_APP_CRED_918273"
_OWNER_USER = "owner_role"
_OWNER_PW = "UNIT_TEST_ONLY_OWNER_CRED_554433"


def _build_url(
    *,
    user: str,
    password: str,
    host: str | None = "127.0.0.1",
    port: int | None = 5433,
    database: str | None = "twiggy_genie_test",
) -> str:
    return URL.create(
        drivername="postgresql+psycopg",
        username=user,
        password=password,
        host=host,
        port=port,
        database=database,
    ).render_as_string(hide_password=False)


def _assert_no_secrets(message: str) -> None:
    for secret in (_TEST_PW, _OWNER_PW, _TEST_USER, _OWNER_USER, "postgresql+psycopg://"):
        assert secret not in message


def test_migration_url_absent_falls_back_to_test_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEST_MIGRATION_DATABASE_URL", raising=False)
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW)
    assert _resolve_safe_migration_database_url(test_url) == test_url
    assert _resolve_safe_migration_database_url(test_url, "   ") == test_url


def test_matching_host_port_and_database_accepted_with_different_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW)
    mig_url = _build_url(user=_OWNER_USER, password=_OWNER_PW)
    monkeypatch.setenv("TEST_MIGRATION_DATABASE_URL", mig_url)
    assert _resolve_safe_migration_database_url(test_url) == mig_url


def test_hostname_match_is_case_insensitive() -> None:
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW, host="LocalHost")
    mig_url = _build_url(user=_OWNER_USER, password=_OWNER_PW, host="localhost")
    assert _resolve_safe_migration_database_url(test_url, mig_url) == mig_url


def test_different_database_rejected_without_leaking_credentials() -> None:
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW, database="twiggy_genie_test")
    mig_url = _build_url(user=_OWNER_USER, password=_OWNER_PW, database="other_db_test")
    with pytest.raises(RuntimeError, match="database") as exc_info:
        _resolve_safe_migration_database_url(test_url, mig_url)
    _assert_no_secrets(str(exc_info.value))


def test_different_host_rejected_without_leaking_credentials() -> None:
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW, host="127.0.0.1")
    mig_url = _build_url(user=_OWNER_USER, password=_OWNER_PW, host="10.0.0.5")
    with pytest.raises(RuntimeError, match="host") as exc_info:
        _resolve_safe_migration_database_url(test_url, mig_url)
    _assert_no_secrets(str(exc_info.value))


def test_different_port_rejected_without_leaking_credentials() -> None:
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW, port=5433)
    mig_url = _build_url(user=_OWNER_USER, password=_OWNER_PW, port=5432)
    with pytest.raises(RuntimeError, match="port") as exc_info:
        _resolve_safe_migration_database_url(test_url, mig_url)
    _assert_no_secrets(str(exc_info.value))


def test_non_test_database_name_rejected_without_leaking_credentials() -> None:
    test_url = _build_url(user=_TEST_USER, password=_TEST_PW, database="twiggy_genie")
    mig_url = _build_url(user=_OWNER_USER, password=_OWNER_PW, database="twiggy_genie")
    with pytest.raises(RuntimeError, match="_test") as exc_info:
        _resolve_safe_migration_database_url(test_url, mig_url)
    _assert_no_secrets(str(exc_info.value))

    # Also reject when only the migration URL targets a non-test DB
    valid_test = _build_url(user=_TEST_USER, password=_TEST_PW, database="twiggy_genie_test")
    with pytest.raises(RuntimeError, match="_test") as exc_info2:
        _resolve_safe_migration_database_url(valid_test, mig_url)
    _assert_no_secrets(str(exc_info2.value))


def test_missing_host_port_or_database_rejected_without_leaking_credentials() -> None:
    valid_test = _build_url(user=_TEST_USER, password=_TEST_PW)

    no_host = _build_url(user=_OWNER_USER, password=_OWNER_PW, host=None)
    with pytest.raises(RuntimeError, match="hostname") as e1:
        _resolve_safe_migration_database_url(valid_test, no_host)
    _assert_no_secrets(str(e1.value))

    no_port = _build_url(user=_OWNER_USER, password=_OWNER_PW, port=None)
    with pytest.raises(RuntimeError, match="port") as e2:
        _resolve_safe_migration_database_url(valid_test, no_port)
    _assert_no_secrets(str(e2.value))

    no_db = _build_url(user=_OWNER_USER, password=_OWNER_PW, database=None)
    with pytest.raises(RuntimeError, match="database name") as e3:
        _resolve_safe_migration_database_url(valid_test, no_db)
    _assert_no_secrets(str(e3.value))

    # Malformed URL also fails closed without echoing credentials
    with pytest.raises(RuntimeError, match="Invalid TEST_MIGRATION_DATABASE_URL") as e4:
        _resolve_safe_migration_database_url(
            valid_test,
            f"not-a-valid-url://{_OWNER_USER}:{_OWNER_PW}@bad:port/twiggy_genie_test",
        )
    _assert_no_secrets(str(e4.value))
