"""Phase 5.1 tests for the Twiggy Genie remote Streamable HTTP MCP foundation."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.middleware.auth_context import auth_context_var
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.database import create_session_factory, get_db
from app.core.security import hash_token
from app.main import create_app
from app.mcp import (
    MCP_ENDPOINT_PATH,
    MCP_SERVER_NAME,
    MCPBearerAuthMiddleware,
    create_mcp_server,
    get_authenticated_user,
    get_current_mcp_context,
    get_mcp_context,
)
from app.models import Allergen, AuthToken, User
from app.services.auth_service import AuthenticationError


def _ensure_allergens(session: Session) -> list[str]:
    existing = set(session.scalars(select(Allergen.code)).all())
    desired = [
        ("dairy", "Dairy"),
        ("egg", "Egg"),
        ("gluten", "Gluten"),
        ("peanut", "Peanut"),
        ("shellfish", "Shellfish"),
        ("soy", "Soy"),
        ("tree_nut", "Tree Nut"),
    ]
    inserted: list[str] = []
    for code, display_name in desired:
        if code not in existing:
            session.add(Allergen(code=code, display_name=display_name))
            inserted.append(code)
    session.flush()
    return inserted


def _create_app_with_session(db_session: Session):
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return application


def _create_app_with_engine(test_engine: Engine):
    application = create_app()
    session_factory = create_session_factory(test_engine)

    def _override_get_db() -> Generator[Session, None, None]:
        session = session_factory()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    application.dependency_overrides[get_db] = _override_get_db
    return application


def _issue_eval_token_via_rest(client: TestClient, **overrides) -> dict:
    payload = {
        "diet": "veg",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "budget": 600,
    }
    payload.update(overrides)
    resp = client.post("/api/eval/token", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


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
    assert server.started, "Live uvicorn test server failed to start."

    base_url = f"http://127.0.0.1:{port}"
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        assert not thread.is_alive(), "Live uvicorn test server did not shut down cleanly."


# ---------------------------------------------------------------------------
# Pure unit tests (no DB required)
# ---------------------------------------------------------------------------


def test_create_mcp_server_registers_all_eight_tools() -> None:
    server = create_mcp_server()
    assert server.name == MCP_SERVER_NAME
    tools = asyncio.run(server.list_tools())
    resources = asyncio.run(server.list_resources())
    prompts = asyncio.run(server.list_prompts())
    assert sorted(tool.name for tool in tools) == [
        "add_to_cart",
        "cancel_order",
        "get_menu",
        "place_order",
        "preview_order",
        "search_restaurants",
        "track_order",
        "view_cart",
    ]
    assert resources == []
    assert prompts == []


def test_create_app_creates_isolated_mcp_runtimes() -> None:
    app1 = create_app()
    app2 = create_app()
    rt1 = app1.state.mcp_runtime
    rt2 = app2.state.mcp_runtime
    assert rt1 is not rt2
    assert rt1.server is not rt2.server
    assert rt1.session_manager is not rt2.session_manager
    assert rt1.route_path == MCP_ENDPOINT_PATH


def test_mcp_context_fails_closed_outside_request() -> None:
    assert get_current_mcp_context() is None
    with pytest.raises(AuthenticationError):
        get_mcp_context()
    with pytest.raises(AuthenticationError):
        get_authenticated_user()


# ---------------------------------------------------------------------------
# Auth middleware rejection & session cleanup (real PostgreSQL)
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_mcp_auth_rejects_missing_malformed_invalid_expired_revoked_inactive(
    db_session: Session,
) -> None:
    _ensure_allergens(db_session)
    application = _create_app_with_session(db_session)
    client = TestClient(application)

    issued = _issue_eval_token_via_rest(client)
    valid_token = issued["access_token"]
    user_id = issued["user_id"]

    # 1. Missing Authorization header
    r_missing = client.post(MCP_ENDPOINT_PATH, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert r_missing.status_code == 401
    assert "Bearer" in r_missing.headers.get("www-authenticate", "")
    assert r_missing.json()["error"] == "invalid_token"

    # 2. Malformed Authorization headers
    for bad_header in [
        "",
        "Basic abc123",
        "Bearer",
        "Bearer   ",
        "Bearer token1 token2",
    ]:
        resp = client.post(
            MCP_ENDPOINT_PATH,
            headers={"Authorization": bad_header},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert resp.status_code == 401, bad_header
        assert "Bearer" in resp.headers.get("www-authenticate", "")

    # 3. Duplicate Authorization headers
    r_dup = client.post(
        MCP_ENDPOINT_PATH,
        headers=[("Authorization", f"Bearer {valid_token}"), ("Authorization", f"Bearer {valid_token}")],
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert r_dup.status_code == 401
    assert valid_token not in r_dup.text

    # 4. Unknown/invalid token (never echoed back)
    unknown_token = "tg_nonexistent_test_token_value"
    r_invalid = client.post(
        MCP_ENDPOINT_PATH,
        headers={"Authorization": f"Bearer {unknown_token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert r_invalid.status_code == 401
    assert unknown_token not in r_invalid.text
    assert r_invalid.json()["error_description"] == "Invalid or expired authentication token."

    # 5. Expired token
    expired = _issue_eval_token_via_rest(client)
    expired_row = db_session.scalar(
        select(AuthToken).where(AuthToken.token_hash == hash_token(expired["access_token"]))
    )
    assert expired_row is not None
    expired_row.created_at = datetime.now(UTC) - timedelta(hours=2)
    expired_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.flush()
    r_expired = client.post(
        MCP_ENDPOINT_PATH,
        headers={"Authorization": f"Bearer {expired['access_token']}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert r_expired.status_code == 401
    assert expired["access_token"] not in r_expired.text

    # 6. Revoked token
    revoked = _issue_eval_token_via_rest(client)
    rev_resp = client.post(
        "/api/auth/revoke",
        headers={"Authorization": f"Bearer {revoked['access_token']}"},
    )
    assert rev_resp.status_code == 200
    r_revoked = client.post(
        MCP_ENDPOINT_PATH,
        headers={"Authorization": f"Bearer {revoked['access_token']}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert r_revoked.status_code == 401
    assert revoked["access_token"] not in r_revoked.text

    # 7. Inactive user with otherwise valid token
    user_row = db_session.get(User, user_id)
    assert user_row is not None
    user_row.is_active = False
    db_session.flush()
    r_inactive = client.post(
        MCP_ENDPOINT_PATH,
        headers={"Authorization": f"Bearer {valid_token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert r_inactive.status_code == 401
    assert valid_token not in r_inactive.text

    # Ensure no context leaked
    assert get_current_mcp_context() is None


@pytest.mark.db
def test_mcp_auth_closes_db_session_on_success_failure_and_downstream_error(
    db_session: Session,
) -> None:
    _ensure_allergens(db_session)
    client = TestClient(_create_app_with_session(db_session))
    valid_token = _issue_eval_token_via_rest(client)["access_token"]

    events: list[str] = []

    @contextmanager
    def _tracking_provider():
        events.append("open")
        try:
            yield db_session
        finally:
            events.append("close")

    async def _ok_app(scope, receive, send):
        ctx = get_mcp_context()
        assert ctx.authenticated_user.user_id is not None
        assert scope["user"].access_token.token == ""  # plaintext never retained
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def _boom_app(scope, receive, send):
        _ = get_authenticated_user()
        raise RuntimeError("downstream boom")

    scope_ok = {
        "type": "http",
        "method": "POST",
        "path": MCP_ENDPOINT_PATH,
        "headers": [(b"authorization", f"Bearer {valid_token}".encode("ascii"))],
    }
    scope_bad = {
        "type": "http",
        "method": "POST",
        "path": MCP_ENDPOINT_PATH,
        "headers": [(b"authorization", b"Bearer invalid_token_xyz")],
    }

    async def _noop_receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict] = []

    async def _capture_send(msg):
        sent.append(msg)

    # 1. Success path closes session and resets context
    mw_ok = MCPBearerAuthMiddleware(_ok_app, session_provider=_tracking_provider)
    asyncio.run(mw_ok(scope_ok, _noop_receive, _capture_send))
    assert events == ["open", "close"]
    assert sent[0]["status"] == 200
    assert get_current_mcp_context() is None
    assert auth_context_var.get() is None

    # 2. Failed auth path closes session and resets context
    events.clear()
    sent.clear()
    asyncio.run(mw_ok(scope_bad, _noop_receive, _capture_send))
    assert events == ["open", "close"]
    assert sent[0]["status"] == 401
    assert get_current_mcp_context() is None
    assert auth_context_var.get() is None

    # 3. Downstream exception still closes session and resets context
    events.clear()
    mw_boom = MCPBearerAuthMiddleware(_boom_app, session_provider=_tracking_provider)
    with pytest.raises(RuntimeError, match="downstream boom"):
        asyncio.run(mw_boom(scope_ok, _noop_receive, _capture_send))
    assert events == ["open", "close"]
    assert get_current_mcp_context() is None
    assert auth_context_var.get() is None


@pytest.mark.db
def test_mcp_context_isolation_across_concurrent_users(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    with session_factory() as setup_session:
        inserted_allergens = _ensure_allergens(setup_session)
        setup_session.commit()

    application = _create_app_with_engine(test_engine)
    client = TestClient(application)
    user_a = _issue_eval_token_via_rest(client, city="Bengaluru")
    user_b = _issue_eval_token_via_rest(client, city="Mumbai")
    assert user_a["user_id"] != user_b["user_id"]

    seen: dict[str, tuple[str, str, str]] = {}

    async def _recording_app(scope, receive, send):
        auth_user = get_authenticated_user()
        label = dict(scope["headers"])[b"x-test-label"].decode("ascii")
        # Yield control so both requests overlap on the event loop.
        await asyncio.sleep(0.05)
        after = get_authenticated_user()
        assert auth_user.user_id == after.user_id
        assert auth_user.token_id == after.token_id
        seen[label] = (
            str(after.user_id),
            str(after.token_id),
            scope["user"].access_token.subject,
        )
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    @contextmanager
    def _engine_provider():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    middleware = MCPBearerAuthMiddleware(_recording_app, session_provider=_engine_provider)

    async def _noop_receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _noop_send(_msg):
        return None

    async def _run_both() -> None:
        scope_a = {
            "type": "http",
            "method": "POST",
            "path": MCP_ENDPOINT_PATH,
            "headers": [
                (b"authorization", f"Bearer {user_a['access_token']}".encode("ascii")),
                (b"x-test-label", b"A"),
            ],
        }
        scope_b = {
            "type": "http",
            "method": "POST",
            "path": MCP_ENDPOINT_PATH,
            "headers": [
                (b"authorization", f"Bearer {user_b['access_token']}".encode("ascii")),
                (b"x-test-label", b"B"),
            ],
        }
        await asyncio.gather(
            middleware(scope_a, _noop_receive, _noop_send),
            middleware(scope_b, _noop_receive, _noop_send),
        )

    try:
        asyncio.run(_run_both())
        assert seen["A"][0] == user_a["user_id"]
        assert seen["A"][2] == user_a["user_id"]
        assert seen["B"][0] == user_b["user_id"]
        assert seen["B"][2] == user_b["user_id"]
        assert seen["A"][1] != seen["B"][1]
        assert get_current_mcp_context() is None
        assert auth_context_var.get() is None
    finally:
        # Clean up committed eval users first (flush for FK order), then allergens.
        with session_factory() as cleanup:
            for uid in (user_a["user_id"], user_b["user_id"]):
                row = cleanup.get(User, uid)
                if row is not None:
                    cleanup.delete(row)
            cleanup.flush()
            for code in inserted_allergens:
                allergen_row = cleanup.get(Allergen, code)
                if allergen_row is not None:
                    cleanup.delete(allergen_row)
            cleanup.commit()


# ---------------------------------------------------------------------------
# End-to-end official MCP Python client tests over real Streamable HTTP
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_mcp_official_client_lifecycle_session_ownership_and_rest_coexistence(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    with session_factory() as setup_session:
        inserted_allergens = _ensure_allergens(setup_session)
        setup_session.commit()

    application = _create_app_with_engine(test_engine)
    user_a: dict | None = None
    user_b: dict | None = None

    try:
        with _run_live_uvicorn(application) as base_url:
            # 1. Existing REST probes and endpoints coexist cleanly
            with httpx2.Client(base_url=base_url) as rest:
                assert rest.get("/health").status_code == 200
                ready_resp = rest.get("/ready")
                assert ready_resp.status_code == 200
                assert ready_resp.json()["database"] == "ok"

                # Unauthenticated /mcp returns 401 without 307 redirect
                mcp_unauth = rest.post(
                    MCP_ENDPOINT_PATH,
                    json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                    follow_redirects=False,
                )
                assert mcp_unauth.status_code == 401
                assert "Bearer" in mcp_unauth.headers.get("www-authenticate", "")

                # Issue two eval tokens through the real REST API
                r_a = rest.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
                )
                r_b = rest.post(
                    "/api/eval/token",
                    json={"diet": "jain", "allergens": [], "city": "Mumbai", "budget": 800},
                )
                assert r_a.status_code == 201 and r_b.status_code == 201
                user_a = r_a.json()
                user_b = r_b.json()

                # Existing REST catalog route still responds normally
                assert rest.get("/api/restaurants").status_code == 200

            # 2. Official MCP Python client: initialize, capabilities, list_tools, session termination
            mcp_url = f"{base_url}{MCP_ENDPOINT_PATH}"
            captured_session_id: list[str] = []

            async def _exercise_official_client() -> None:
                async with httpx2.AsyncClient(
                    headers={"Authorization": f"Bearer {user_a['access_token']}"},
                ) as http_client:
                    async with streamable_http_client(
                        mcp_url,
                        http_client=http_client,
                        terminate_on_close=True,
                    ) as (read_stream, write_stream):
                        async with ClientSession(read_stream, write_stream) as session:
                            init_result = await session.initialize()
                            assert init_result.server_info.name == MCP_SERVER_NAME
                            assert init_result.protocol_version

                            tools_result = await session.list_tools()
                            assert sorted(tool.name for tool in tools_result.tools) == [
                                "add_to_cart",
                                "cancel_order",
                                "get_menu",
                                "place_order",
                                "preview_order",
                                "search_restaurants",
                                "track_order",
                                "view_cart",
                            ]

                            resources_result = await session.list_resources()
                            assert resources_result.resources == []

                            prompts_result = await session.list_prompts()
                            assert prompts_result.prompts == []

                # 3. Verify cross-user session isolation directly on raw HTTP Streamable HTTP
                async with httpx2.AsyncClient(base_url=base_url) as raw_client:
                    init_payload = {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "pytest-isolation", "version": "0.1.0"},
                        },
                    }
                    init_headers = {
                        "Authorization": f"Bearer {user_a['access_token']}",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    }
                    resp_init = await raw_client.post(
                        MCP_ENDPOINT_PATH,
                        headers=init_headers,
                        json=init_payload,
                        follow_redirects=False,
                    )
                    assert resp_init.status_code == 200, resp_init.text
                    session_id = resp_init.headers.get("mcp-session-id")
                    assert session_id
                    captured_session_id.append(session_id)

                    # User B tries to use User A's session ID -> 404 (not found / ownership denied)
                    hijack_resp = await raw_client.post(
                        MCP_ENDPOINT_PATH,
                        headers={
                            "Authorization": f"Bearer {user_b['access_token']}",
                            "Accept": "application/json, text/event-stream",
                            "Content-Type": "application/json",
                            "Mcp-Session-Id": session_id,
                        },
                        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    )
                    assert hijack_resp.status_code == 404

                    # Forged Host header rejected by DNS rebinding protection
                    evil_host_resp = await raw_client.post(
                        MCP_ENDPOINT_PATH,
                        headers={
                            **init_headers,
                            "Host": "evil.example.com",
                        },
                        json=init_payload,
                    )
                    assert evil_host_resp.status_code in (400, 421)

                    # Clean DELETE terminates User A's session
                    del_resp = await raw_client.delete(
                        MCP_ENDPOINT_PATH,
                        headers={
                            "Authorization": f"Bearer {user_a['access_token']}",
                            "Mcp-Session-Id": session_id,
                        },
                    )
                    assert del_resp.status_code in (200, 204)

                    # Reusing terminated session ID returns 404
                    after_del = await raw_client.post(
                        MCP_ENDPOINT_PATH,
                        headers={
                            **init_headers,
                            "Mcp-Session-Id": session_id,
                        },
                        json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                    )
                    assert after_del.status_code == 404

            asyncio.run(_exercise_official_client())
            assert len(captured_session_id) == 1
    finally:
        with session_factory() as cleanup:
            for item in (user_a, user_b):
                if item is not None:
                    row = cleanup.get(User, item["user_id"])
                    if row is not None:
                        cleanup.delete(row)
            cleanup.flush()
            for code in inserted_allergens:
                allergen_row = cleanup.get(Allergen, code)
                if allergen_row is not None:
                    cleanup.delete(allergen_row)
            cleanup.commit()
