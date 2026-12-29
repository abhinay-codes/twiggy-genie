"""Phase 8.4.2 tests: Argon2id auth, register/login, token scopes, strict headers & logout-all."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx2
import psycopg
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import ALLOWED_TOOLS, AuthenticatedMCPClient, ExtractedIntent, PostgresCheckpointerManager, to_psycopg_dsn
from app.agent.config import AgentRuntimeConfig
from app.api.chat import get_chat_checkpointer, get_intent_extractor
from app.core.database import create_session_factory, get_db
from app.core.security import (
    MAX_PASSWORD_LENGTH,
    generate_opaque_token,
    hash_password,
    hash_token,
    parse_authorization_headers,
    verify_password,
)
from app.main import create_app
from app.mcp import MCP_ENDPOINT_PATH
from app.mcp.auth import extract_bearer_token_from_headers
from app.models import AgentConversation, AuthToken, User, UserProfile
from app.repositories import auth_repository
from app.schemas.auth import EvalTokenRequest, LoginRequest, RegisterRequest
from app.services import auth_service
from app.services.auth_service import AccountConflictError, AuthenticationError


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _run_live_uvicorn(application) -> Generator[str, None, None]:
    port = _free_port()
    config = uvicorn.Config(
        application,
        host="127.0.0.1",
        port=port,
        log_level="error",
        lifespan="on",
        ws="none",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        assert not thread.is_alive()


def _client_for_session(db_session: Session) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: (yield db_session)
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Password Security & Strict Authorization Header Parsing (non-DB)
# ---------------------------------------------------------------------------


def test_argon2id_password_hashing_and_malformed_inputs() -> None:
    raw = "CorrectHorseBattery99"
    hashed = hash_password(raw)
    assert hashed != raw
    assert hashed.startswith("$argon2id$")
    assert verify_password(raw, hashed) is True
    assert verify_password("WrongPassword99", hashed) is False

    # Malformed / unsafe inputs never raise and return False on verify.
    for bad_verify in ("", "a\x00b", "x" * (MAX_PASSWORD_LENGTH + 1), None):
        assert verify_password(bad_verify, hashed) is False  # type: ignore[arg-type]
    assert verify_password(raw, None) is False
    assert verify_password(raw, "not-a-valid-hash") is False
    assert verify_password(raw, "") is False

    for bad_hash in ("", "short", "   " * 4, "a\x00bcdefgh", "x" * (MAX_PASSWORD_LENGTH + 1)):
        with pytest.raises(ValueError):
            hash_password(bad_hash)


def test_unified_authorization_header_parser_rejects_duplicates_and_malformed() -> None:
    tok, has = parse_authorization_headers([])
    assert (tok, has) == (None, False)

    tok, has = parse_authorization_headers(["Bearer abc_123-XYZ"])
    assert (tok, has) == ("abc_123-XYZ", True)

    tok, has = parse_authorization_headers([b"bearer abc_123-XYZ"])
    assert (tok, has) == ("abc_123-XYZ", True)

    secret = "SUPER_SECRET_TOKEN_XYZ"
    for bad in (
        [f"Bearer {secret}", f"Bearer {secret}_2"],
        [f"Bearer {secret}".encode(), b"Bearer other"],
        ["Basic " + secret],
        ["Bearer"],
        ["Bearer   "],
        [f"Bearer  {secret}"],
        [f"Bearer {secret} extra"],
        [f"Bearer {secret}\nInjected"],
        [f"Bearer {secret}\x00"],
        [""],
    ):
        with pytest.raises(ValueError) as exc_info:
            parse_authorization_headers(bad)
        assert secret not in str(exc_info.value)

    # MCP helper delegates to the exact same parser.
    with pytest.raises(AuthenticationError) as mcp_exc:
        extract_bearer_token_from_headers(
            [(b"authorization", b"Bearer tok1"), (b"Authorization", b"Bearer tok2")]
        )
    assert "Duplicate" in str(mcp_exc.value)
    assert "tok1" not in str(mcp_exc.value)
    assert "tok2" not in str(mcp_exc.value)


# ---------------------------------------------------------------------------
# 2. Registration, Login, Email Normalization, Timing & Disabled Accounts
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_register_login_normalization_validation_and_disabled_account(
    db_session: Session,
) -> None:
    client = _client_for_session(db_session)

    # Reject privileged fields & short passwords.
    for bad_payload in (
        {"email": "a@b.com", "password": "Password123", "city": "Bengaluru", "role": "admin"},
        {"email": "a@b.com", "password": "Password123", "city": "Bengaluru", "is_eval_user": True},
        {"email": "a@b.com", "password": "Password123", "city": "Bengaluru", "user_id": str(uuid4())},
        {"email": "a@b.com", "password": "Password123", "city": "Bengaluru", "token_scope": "mcp"},
        {"email": "a@b.com", "password": "short", "city": "Bengaluru"},
    ):
        assert client.post("/api/auth/register", json=bad_payload).status_code == 422

    # Register with mixed-case/padded email.
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "  Alice.Phase842@Example.COM  ",
            "password": "StrongPassword!1",
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": [],
        },
    )
    assert reg.status_code == 201, reg.text
    reg_data = reg.json()
    uid = UUID(reg_data["user_id"])
    assert reg_data["token_scope"] == "api"
    assert reg_data["token_type"] == "bearer"
    assert "password" not in reg.text.lower()
    assert "token_hash" not in reg_data

    user_row = db_session.get(User, uid)
    assert user_row is not None
    assert user_row.email == "alice.phase842@example.com"
    assert user_row.role == "customer"
    assert user_row.is_eval_user is False
    assert user_row.password_hash is not None
    assert user_row.password_hash.startswith("$argon2id$")
    assert "StrongPassword!1" not in user_row.password_hash

    tok_row = db_session.scalar(select(AuthToken).where(AuthToken.user_id == uid))
    assert tok_row is not None
    assert tok_row.token_hash == hash_token(reg_data["access_token"])
    assert tok_row.token_scope == "api"

    # Case-insensitive duplicate email rejected with 409.
    dup = client.post(
        "/api/auth/register",
        json={
            "email": "ALICE.PHASE842@example.com",
            "password": "AnotherPassword!2",
            "city": "Mumbai",
        },
    )
    assert dup.status_code == 409

    # Login with normalized email succeeds & returns new api token.
    login_ok = client.post(
        "/api/auth/login",
        json={"email": "  ALICE.phase842@example.com ", "password": "StrongPassword!1"},
    )
    assert login_ok.status_code == 200
    assert login_ok.json()["token_scope"] == "api"
    assert login_ok.json()["access_token"] != reg_data["access_token"]

    # Wrong password & unknown email return identical generic 401 message.
    bad_pw = client.post(
        "/api/auth/login",
        json={"email": "alice.phase842@example.com", "password": "WrongPassword!9"},
    )
    unknown = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword!9"},
    )
    assert bad_pw.status_code == 401
    assert unknown.status_code == 401
    assert bad_pw.json() == unknown.json() == {"detail": "Invalid email or password."}

    # Disabled account rejected on both login and existing bearer token.
    user_row.is_active = False
    db_session.flush()
    disabled_login = client.post(
        "/api/auth/login",
        json={"email": "alice.phase842@example.com", "password": "StrongPassword!1"},
    )
    assert disabled_login.status_code == 401
    assert disabled_login.json() == {"detail": "Invalid email or password."}
    assert (
        client.get(
            f"/api/profiles/{uid}",
            headers={"Authorization": f"Bearer {reg_data['access_token']}"},
        ).status_code
        == 401
    )

    # Expired token rejected.
    with pytest.raises(AuthenticationError):
        auth_service.authenticate_bearer_token(
            db_session,
            reg_data["access_token"],
            now=datetime.now(UTC) + timedelta(hours=25),
        )


@pytest.mark.db
def test_concurrent_duplicate_registration_and_migration_0005(
    test_database_url: str,
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    email = f"race.{uuid4().hex[:8]}@example.com"
    barrier = threading.Barrier(2)
    created_ids: list[UUID] = []
    lock = threading.Lock()

    def _worker(variant_email: str) -> str:
        with session_factory() as s:
            barrier.wait(timeout=5.0)
            try:
                resp = auth_service.register_user(
                    s,
                    RegisterRequest(
                        email=variant_email,
                        password="StrongPassword!1",
                        city="Bengaluru",
                    ),
                )
                with lock:
                    created_ids.append(resp.user_id)
                return "ok"
            except AccountConflictError:
                return "conflict"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_worker, [email.lower(), email.upper()]))
        assert sorted(outcomes) == ["conflict", "ok"]
        assert len(created_ids) == 1

        # Direct DB check: mixed-case insert fails against uq_users_email_lower.
        with session_factory() as s:
            s.add(
                User(
                    email=email.upper(),
                    password_hash=hash_password("StrongPassword!2"),
                    role="customer",
                    is_eval_user=False,
                    is_active=True,
                )
            )
            with pytest.raises(IntegrityError):
                s.flush()
            s.rollback()
    finally:
        with session_factory() as cleanup:
            if created_ids:
                cleanup.execute(delete(AuthToken).where(AuthToken.user_id.in_(created_ids)))
                cleanup.execute(delete(UserProfile).where(UserProfile.user_id.in_(created_ids)))
                cleanup.execute(delete(User).where(User.id.in_(created_ids)))
                cleanup.commit()


# ---------------------------------------------------------------------------
# 3. Token Scope Matrix, Duplicate Headers on Live ASGI, Chat Delegation & Logout-All
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_scope_enforcement_rest_mcp_duplicate_headers_and_logout_all(
    test_database_url: str,
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    test_schema = "langgraph_p842_test"
    user_ids: list[UUID] = []

    with PostgresCheckpointerManager(
        database_url=test_database_url,
        schema_name=test_schema,
        min_size=1,
        max_size=2,
    ) as cp_manager:
        application = create_app()

        def _override_get_db():
            s = session_factory()
            try:
                yield s
            except Exception:
                s.rollback()
                raise
            finally:
                s.close()

        class _GeneralExtractor:
            async def extract_intent(self, *_a, **_kw):
                return ExtractedIntent(intent="view_cart")

        application.dependency_overrides[get_db] = _override_get_db
        application.dependency_overrides[get_chat_checkpointer] = lambda: cp_manager.async_saver
        application.dependency_overrides[get_intent_extractor] = lambda: _GeneralExtractor()

        try:
            with _run_live_uvicorn(application) as base_url:
                with patch(
                    "app.api.chat.get_agent_config",
                    return_value=AgentRuntimeConfig(
                        gemini_api_key=None,
                        gemini_model="gemini-2.5-flash",
                        mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                        llm_timeout_seconds=10.0,
                        conversation_ttl_seconds=86400,
                        pending_preview_ttl_seconds=600,
                        checkpoint_schema=test_schema,
                        secret_encryption_key=None,
                        database_url=test_database_url,
                    ),
                ):
                    with httpx2.Client(base_url=base_url, timeout=15.0) as client:
                        # 1. Register Customer A (two api tokens) and Customer B (one api token)
                        email_a = f"cust.a.{uuid4().hex[:8]}@example.com"
                        email_b = f"cust.b.{uuid4().hex[:8]}@example.com"
                        reg_a = client.post(
                            "/api/auth/register",
                            json={"email": email_a, "password": "StrongPassword!1", "city": "Bengaluru"},
                        ).json()
                        log_a2 = client.post(
                            "/api/auth/login",
                            json={"email": email_a, "password": "StrongPassword!1"},
                        ).json()
                        reg_b = client.post(
                            "/api/auth/register",
                            json={"email": email_b, "password": "StrongPassword!1", "city": "Pune"},
                        ).json()

                        ev = client.post(
                            "/api/eval/token",
                            json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
                        ).json()

                        uid_a = UUID(reg_a["user_id"])
                        uid_b = UUID(reg_b["user_id"])
                        uid_e = UUID(ev["user_id"])
                        user_ids.extend([uid_a, uid_b, uid_e])

                        api_a1 = reg_a["access_token"]
                        api_a2 = log_a2["access_token"]
                        api_b1 = reg_b["access_token"]
                        eval_tok = ev["access_token"]

                        # Create a genuine mcp-scoped token for Customer A directly in DB.
                        mcp_tok = generate_opaque_token()
                        now = datetime.now(UTC)
                        with session_factory() as s:
                            auth_repository.create_auth_token(
                                s,
                                user_id=uid_a,
                                token_hash=hash_token(mcp_tok),
                                token_scope="mcp",
                                created_at=now,
                                expires_at=now + timedelta(hours=1),
                            )
                            s.commit()

                        # 2. API token accepted by REST commerce routes
                        assert client.get(
                            f"/api/profiles/{uid_a}",
                            headers={"Authorization": f"Bearer {api_a1}"},
                        ).status_code == 200
                        assert client.get(
                            "/api/cart",
                            headers={"Authorization": f"Bearer {api_a1}"},
                        ).status_code == 200

                        # 3. API token REJECTED by eval-only simulator AND direct /mcp!
                        assert client.post(
                            f"/api/orders/{uuid4()}/simulate-next",
                            headers={"Authorization": f"Bearer {api_a1}"},
                        ).status_code == 403
                        mcp_with_api = client.post(
                            "/mcp",
                            headers={"Authorization": f"Bearer {api_a1}"},
                            json={},
                        )
                        assert mcp_with_api.status_code == 403
                        assert mcp_with_api.json()["error"] == "insufficient_scope"

                        # 4. API token STILL works on POST /api/chat via ephemeral mcp delegation (revoked after turn!)
                        chat_resp = client.post(
                            "/api/chat",
                            headers={"Authorization": f"Bearer {api_a1}"},
                            json={"message": "view my cart"},
                        )
                        assert chat_resp.status_code == 200, chat_resp.text
                        with session_factory() as s:
                            eph_rows = list(
                                s.scalars(
                                    select(AuthToken).where(
                                        AuthToken.user_id == uid_a,
                                        AuthToken.label == "chat_ephemeral_mcp",
                                    )
                                ).all()
                            )
                            assert len(eph_rows) == 1
                            assert eph_rows[0].revoked_at is not None

                        # 5. Eval token REJECTED by customer-only POST /api/auth/logout-all
                        assert client.post(
                            "/api/auth/logout-all",
                            headers={"Authorization": f"Bearer {eval_tok}"},
                        ).status_code == 403

                        # 6. Eval token remains functional on eval REST workflows
                        assert client.get(
                            f"/api/profiles/{uid_e}",
                            headers={"Authorization": f"Bearer {eval_tok}"},
                        ).status_code == 200

                        # 7. MCP token REJECTED by ALL customer/commerce REST routes
                        for method, path in (
                            ("GET", f"/api/profiles/{uid_a}"),
                            ("GET", "/api/cart"),
                            ("GET", "/api/orders"),
                            ("POST", "/api/auth/logout-all"),
                        ):
                            r = client.request(
                                method,
                                path,
                                headers={"Authorization": f"Bearer {mcp_tok}"},
                            )
                            assert r.status_code == 403, f"Expected 403 for {method} {path}, got {r.status_code}"

                        # 8. MCP token works on /mcp AND eval token works on /mcp
                        async def _check_mcp():
                            async with AuthenticatedMCPClient(
                                bearer_token=mcp_tok,
                                mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                            ) as c_mcp:
                                tools = await c_mcp.discover_tools()
                                assert set(tools.tool_names) == ALLOWED_TOOLS
                            async with AuthenticatedMCPClient(
                                bearer_token=eval_tok,
                                mcp_server_url=f"{base_url}{MCP_ENDPOINT_PATH}",
                            ) as c_eval:
                                res = await c_eval.invoke_tool("view_cart", {})
                                assert res["items"] == []

                        asyncio.run(_check_mcp())

                        # 9. Duplicate Authorization headers rejected (401) on REST AND MCP
                        dup_rest = client.get(
                            "/api/cart",
                            headers=[("Authorization", f"Bearer {api_a1}"), ("Authorization", f"Bearer {api_a2}")],
                        )
                        assert dup_rest.status_code == 401
                        dup_mcp = client.post(
                            "/mcp",
                            headers=[("Authorization", f"Bearer {mcp_tok}"), ("Authorization", f"Bearer {eval_tok}")],
                            json={},
                        )
                        assert dup_mcp.status_code == 401

                        # 10. Logout-all revokes ALL active API tokens for Customer A ONLY
                        lo = client.post(
                            "/api/auth/logout-all",
                            headers={"Authorization": f"Bearer {api_a1}"},
                        )
                        assert lo.status_code == 200
                        assert lo.json() == {"status": "revoked", "revoked_count": 2}

                        # Both api_a1 and api_a2 are now invalid!
                        assert client.get("/api/cart", headers={"Authorization": f"Bearer {api_a1}"}).status_code == 401
                        assert client.get("/api/cart", headers={"Authorization": f"Bearer {api_a2}"}).status_code == 401

                        # Customer B's api token and Customer A's mcp token remain valid!
                        assert client.get("/api/cart", headers={"Authorization": f"Bearer {api_b1}"}).status_code == 200
                        assert client.post(
                            "/api/auth/revoke",
                            headers={"Authorization": f"Bearer {mcp_tok}"},
                        ).status_code == 200
        finally:
            with session_factory() as cleanup:
                cleanup.execute(
                    delete(AgentConversation).where(AgentConversation.user_id.in_(user_ids))
                )
                cleanup.execute(delete(AuthToken).where(AuthToken.user_id.in_(user_ids)))
                cleanup.execute(delete(UserProfile).where(UserProfile.user_id.in_(user_ids)))
                cleanup.execute(delete(User).where(User.id.in_(user_ids)))
                cleanup.commit()
            with psycopg.connect(to_psycopg_dsn(test_database_url), autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(f"DROP SCHEMA IF EXISTS {test_schema} CASCADE")
