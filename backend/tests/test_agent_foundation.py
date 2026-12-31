"""Phase 6.2 tests for LangGraph foundation, state, conversations, checkpointer, and secret vault."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time as dt_time, timedelta
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from cryptography.fernet import Fernet
from langchain_core.messages import HumanMessage
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from app.agent import (
    ConversationExpiredError,
    ConversationNotFoundError,
    PostgresCheckpointerManager,
    PreviewSecretConflictError,
    PreviewSecretConsumedError,
    PreviewSecretExpiredError,
    PreviewSecretNotFoundError,
    SecretVaultConfigError,
    SecretVaultDecryptionError,
    build_agent_graph,
    build_initial_state,
    claim_pending_preview_secret,
    create_conversation,
    decrypt_preview_secret,
    encrypt_preview_secret,
    get_agent_config,
    get_owned_conversation,
    sanitize_profile_context,
    store_pending_preview_secret,
    to_psycopg_dsn,
    update_conversation_status,
    validate_agent_state,
    validate_schema_name,
)
from app.core.config import Settings
from app.core.database import create_session_factory
from app.core.security import hash_token
from app.models import (
    AgentConversation,
    AgentPendingPreview,
    Cart,
    OrderPreview,
    Restaurant,
    User,
)

_DUMMY_DB = "postgresql+psycopg://twiggy_user:placeholder@127.0.0.1:5432/twiggy_genie_unit_placeholder"


# ---------------------------------------------------------------------------
# A. Configuration tests
# ---------------------------------------------------------------------------


def test_agent_settings_defaults_and_secret_masking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate default assertions from `.env` and shell overrides without touching user config.
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("MCP_SERVER_URL", raising=False)
    monkeypatch.delenv("AGENT_LLM_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("AGENT_CONVERSATION_TTL_SECONDS", raising=False)
    monkeypatch.delenv("AGENT_PENDING_PREVIEW_TTL_SECONDS", raising=False)
    monkeypatch.delenv("AGENT_CHECKPOINT_SCHEMA", raising=False)
    fernet_key = Fernet.generate_key().decode("ascii")
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=_DUMMY_DB,
        gemini_api_key="super-secret-gemini-value",
        agent_secret_encryption_key=fernet_key,
    )
    assert s.gemini_model == "gemini-2.5-flash"
    assert s.mcp_server_url == "http://127.0.0.1:8000/mcp"
    assert s.agent_llm_timeout_seconds == 20.0
    assert s.agent_conversation_ttl_seconds == 86400
    assert s.agent_pending_preview_ttl_seconds == 600
    assert s.agent_checkpoint_schema == "langgraph_checkpoints"
    # SecretStr masks values in repr/str
    assert "super-secret-gemini-value" not in repr(s)
    assert fernet_key not in repr(s)

    cfg = get_agent_config(s)
    assert cfg.gemini_api_key is not None
    assert cfg.secret_encryption_key is not None
    assert "super-secret-gemini-value" not in repr(cfg)
    assert fernet_key not in repr(cfg)


def test_agent_settings_gemini_optional_and_invalid_values_rejected() -> None:
    # Disable `.env` loading so local placeholder keys never affect default-None checks.
    s = Settings(_env_file=None, database_url=_DUMMY_DB)  # type: ignore[call-arg]
    assert s.gemini_api_key is None
    assert s.agent_secret_encryption_key is None

    with pytest.raises(ValidationError):
        Settings(database_url=_DUMMY_DB, mcp_server_url="ftp://invalid-scheme")
    with pytest.raises(ValidationError):
        Settings(database_url=_DUMMY_DB, agent_checkpoint_schema="bad-schema; DROP TABLE users;")
    with pytest.raises(ValidationError):
        Settings(database_url=_DUMMY_DB, agent_secret_encryption_key="not-a-fernet-key")
    with pytest.raises(ValidationError):
        Settings(database_url=_DUMMY_DB, agent_llm_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(database_url=_DUMMY_DB, agent_conversation_ttl_seconds=10)

    assert validate_schema_name("langgraph_checkpoints") == "langgraph_checkpoints"
    with pytest.raises(ValueError):
        validate_schema_name("BadName")
    assert to_psycopg_dsn("postgresql+psycopg://u:p@h:5432/db") == "postgresql://u:p@h:5432/db"


# ---------------------------------------------------------------------------
# B. AgentState validation, reducer & secret-key rejection tests
# ---------------------------------------------------------------------------


def test_agent_state_validation_sanitization_and_secret_rejection() -> None:
    uid = uuid4()
    cid = uuid4()
    profile = sanitize_profile_context(
        {
            "diet": "jain",
            "jain_required": True,
            "allergens": ["peanut", "dairy"],
            "city": "Bengaluru",
            "budget": 500.0,
            "email": "should-be-dropped@example.com",
            "password_hash": "must-not-appear",
        }
    )
    assert profile == {
        "diet": "jain",
        "jain_required": True,
        "allergens": ["peanut", "dairy"],
        "city": "Bengaluru",
        "budget": 500.0,
    }

    state = build_initial_state(
        user_id=uid,
        conversation_id=cid,
        user_profile=profile,
        messages=[HumanMessage(content="Find me Jain food")],
    )
    assert state["user_id"] == str(uid)
    assert state["conversation_id"] == str(cid)
    assert state["workflow_status"] == "idle"
    validate_agent_state(state)

    # Reject invalid workflow status
    bad_status = dict(state)
    bad_status["workflow_status"] = "bogus_status"
    with pytest.raises(ValueError, match="workflow_status"):
        validate_agent_state(bad_status)

    # Reject bearer/confirmation secrets anywhere (including nested dicts)
    for forbidden_key in (
        "access_token",
        "bearer_token",
        "confirmation_token",
        "high_value_confirmation_token",
        "password_hash",
    ):
        poisoned = dict(state)
        poisoned["checkout_preview"] = {forbidden_key: "secret-value"}
        with pytest.raises(ValueError, match=forbidden_key):
            validate_agent_state(poisoned)


# ---------------------------------------------------------------------------
# E (unit). Fernet encryption round trip & wrong-key rejection
# ---------------------------------------------------------------------------


def test_secret_vault_encryption_roundtrip_and_wrong_key() -> None:
    key1 = SecretStr(Fernet.generate_key().decode("ascii"))
    key2 = SecretStr(Fernet.generate_key().decode("ascii"))
    plaintext = "tg_confirm_token_example_value"

    ct = encrypt_preview_secret(plaintext, encryption_key=key1)
    assert plaintext not in ct
    assert decrypt_preview_secret(ct, encryption_key=key1) == plaintext

    with pytest.raises(SecretVaultDecryptionError):
        decrypt_preview_secret(ct, encryption_key=key2)

    with pytest.raises(SecretVaultConfigError):
        encrypt_preview_secret(plaintext, encryption_key=None)


# ---------------------------------------------------------------------------
# C + E (PostgreSQL). Conversation ownership & encrypted preview vault
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_conversation_ownership_expiry_and_status_updates(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    user_ids = []
    with session_factory() as s:
        u1 = User(role="eval_user", is_eval_user=True)
        u2 = User(role="eval_user", is_eval_user=True)
        s.add_all([u1, u2])
        s.commit()
        user_ids = [u1.id, u2.id]

    try:
        with session_factory() as s:
            now = datetime.now(UTC)
            conv = create_conversation(s, user_id=user_ids[0], ttl_seconds=600, now=now)
            assert conv.status == "active"

            # Owner can retrieve
            loaded = get_owned_conversation(
                s, conversation_id=conv.conversation_id, user_id=user_ids[0], now=now
            )
            assert loaded.conversation_id == conv.conversation_id

            # Cross-user access denied
            with pytest.raises(ConversationNotFoundError):
                get_owned_conversation(
                    s, conversation_id=conv.conversation_id, user_id=user_ids[1], now=now
                )

            # Status update works for owner
            updated = update_conversation_status(
                s,
                conversation_id=conv.conversation_id,
                user_id=user_ids[0],
                status="awaiting_confirmation",
                now=now + timedelta(seconds=5),
            )
            assert updated.status == "awaiting_confirmation"

            # Expired conversation rejected
            with pytest.raises(ConversationExpiredError):
                get_owned_conversation(
                    s,
                    conversation_id=conv.conversation_id,
                    user_id=user_ids[0],
                    now=now + timedelta(seconds=601),
                )
    finally:
        with session_factory() as cleanup:
            cleanup.execute(
                delete(AgentConversation).where(AgentConversation.user_id.in_(user_ids))
            )
            cleanup.execute(delete(User).where(User.id.in_(user_ids)))
            cleanup.commit()


@pytest.mark.db
def test_secret_vault_db_ownership_expiry_atomic_claim_and_no_plaintext(
    test_engine: Engine,
) -> None:
    session_factory = create_session_factory(test_engine)
    enc_key = SecretStr(Fernet.generate_key().decode("ascii"))
    wrong_key = SecretStr(Fernet.generate_key().decode("ascii"))
    plain_confirm = "confirm_secret_plaintext_abc123"
    plain_hv = "hv_secret_plaintext_xyz789"
    rest_id = "AV01"
    user_ids = []
    preview_id = None
    cart_id = None

    with session_factory() as s:
        u1 = User(role="eval_user", is_eval_user=True)
        u2 = User(role="eval_user", is_eval_user=True)
        r = Restaurant(
            id=rest_id,
            name="Vault Test Kitchen",
            city="Bengaluru",
            cuisine="South Indian",
            description="Test.",
            lat=Decimal("12.971600"),
            lng=Decimal("77.594600"),
            rating=Decimal("4.5"),
            open_time=dt_time(9, 0),
            close_time=dt_time(22, 0),
            is_open=True,
            is_active=True,
            price_band=2,
        )
        s.add_all([u1, u2, r])
        s.flush()
        user_ids = [u1.id, u2.id]

        cart = Cart(user_id=u1.id, restaurant_id=rest_id, status="active", version=1)
        s.add(cart)
        s.flush()
        cart_id = cart.id

        now = datetime.now(UTC)
        preview = OrderPreview(
            token_hash=hash_token(plain_confirm),
            user_id=u1.id,
            cart_id=cart.id,
            restaurant_id=rest_id,
            cart_version=1,
            cart_hash=hash_token("canonical-cart-hash"),
            items_snapshot=[],
            subtotal=Decimal("2500.00"),
            delivery_fee=Decimal("0.00"),
            tax_amount=Decimal("0.00"),
            total_amount=Decimal("2500.00"),
            eta_minutes=30,
            requires_high_value_confirm=True,
            expires_at=now + timedelta(minutes=10),
            created_at=now,
        )
        s.add(preview)
        s.commit()
        preview_id = preview.id

    try:
        with session_factory() as s:
            now = datetime.now(UTC)
            conv1 = create_conversation(s, user_id=user_ids[0], now=now)
            conv2 = create_conversation(s, user_id=user_ids[0], now=now)

            # Store encrypted preview secret
            stored = store_pending_preview_secret(
                s,
                conversation_id=conv1.conversation_id,
                user_id=user_ids[0],
                preview_id=preview_id,
                confirmation_token=plain_confirm,
                high_value_confirmation_token=plain_hv,
                total_amount=Decimal("2500.00"),
                encryption_key=enc_key,
                ttl_seconds=600,
                now=now,
            )

            # Plaintext tokens MUST NOT appear in DB columns
            raw_row = s.execute(
                text(
                    "SELECT encrypted_confirmation_token, encrypted_high_value_confirmation_token "
                    "FROM agent_pending_previews WHERE id = :id"
                ),
                {"id": stored.id},
            ).one()
            assert plain_confirm not in raw_row[0]
            assert plain_hv not in raw_row[1]

            # Duplicate active record for same preview_id rejected
            with pytest.raises(PreviewSecretConflictError):
                store_pending_preview_secret(
                    s,
                    conversation_id=conv1.conversation_id,
                    user_id=user_ids[0],
                    preview_id=preview_id,
                    confirmation_token=plain_confirm,
                    total_amount=Decimal("2500.00"),
                    encryption_key=enc_key,
                    now=now,
                )

            # Cross-user claim denied
            with pytest.raises(ConversationNotFoundError):
                claim_pending_preview_secret(
                    s,
                    conversation_id=conv1.conversation_id,
                    user_id=user_ids[1],
                    preview_id=preview_id,
                    encryption_key=enc_key,
                    now=now,
                )

            # Wrong conversation denied
            with pytest.raises(PreviewSecretNotFoundError):
                claim_pending_preview_secret(
                    s,
                    conversation_id=conv2.conversation_id,
                    user_id=user_ids[0],
                    preview_id=preview_id,
                    encryption_key=enc_key,
                    now=now,
                )

            # Wrong encryption key rejects AND rolls back consumed_at!
            with pytest.raises(SecretVaultDecryptionError):
                claim_pending_preview_secret(
                    s,
                    conversation_id=conv1.conversation_id,
                    user_id=user_ids[0],
                    preview_id=preview_id,
                    encryption_key=wrong_key,
                    now=now,
                )
            refreshed = s.get(AgentPendingPreview, stored.id)
            assert refreshed is not None and refreshed.consumed_at is None

            # Expired claim rejected
            with pytest.raises(PreviewSecretExpiredError):
                claim_pending_preview_secret(
                    s,
                    conversation_id=conv1.conversation_id,
                    user_id=user_ids[0],
                    preview_id=preview_id,
                    encryption_key=enc_key,
                    now=now + timedelta(seconds=601),
                )

            # Valid atomic claim succeeds once
            claimed = claim_pending_preview_secret(
                s,
                conversation_id=conv1.conversation_id,
                user_id=user_ids[0],
                preview_id=preview_id,
                encryption_key=enc_key,
                now=now + timedelta(seconds=5),
            )
            assert claimed.confirmation_token == plain_confirm
            assert claimed.high_value_confirmation_token == plain_hv

            # Replay claim rejected
            with pytest.raises(PreviewSecretConsumedError):
                claim_pending_preview_secret(
                    s,
                    conversation_id=conv1.conversation_id,
                    user_id=user_ids[0],
                    preview_id=preview_id,
                    encryption_key=enc_key,
                    now=now + timedelta(seconds=10),
                )
    finally:
        with session_factory() as cleanup:
            cleanup.execute(delete(AgentPendingPreview).where(AgentPendingPreview.user_id.in_(user_ids)))
            cleanup.execute(delete(AgentConversation).where(AgentConversation.user_id.in_(user_ids)))
            if preview_id is not None:
                cleanup.execute(delete(OrderPreview).where(OrderPreview.id == preview_id))
            if cart_id is not None:
                cleanup.execute(delete(Cart).where(Cart.id == cart_id))
            cleanup.execute(delete(Restaurant).where(Restaurant.id == rest_id))
            cleanup.execute(delete(User).where(User.id.in_(user_ids)))
            cleanup.commit()


# ---------------------------------------------------------------------------
# D + F (PostgreSQL). PostgresSaver checkpointer & minimal StateGraph skeleton
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_postgres_checkpointer_graph_roundtrip_isolation_and_no_secrets(
    test_database_url: str,
    test_engine: Engine,
) -> None:
    test_schema = "langgraph_checkpoints_test"
    session_factory = create_session_factory(test_engine)
    fake_bearer = "tg_must_never_appear_in_checkpoints_999"
    user_ids = []

    with session_factory() as s:
        u1 = User(role="eval_user", is_eval_user=True)
        u2 = User(role="eval_user", is_eval_user=True)
        s.add_all([u1, u2])
        s.commit()
        user_ids = [u1.id, u2.id]

    try:
        with PostgresCheckpointerManager(
            database_url=test_database_url,
            schema_name=test_schema,
            min_size=1,
            max_size=2,
        ) as manager:
            graph = build_agent_graph(checkpointer=manager.saver)

            with session_factory() as s:
                conv_a = create_conversation(s, user_id=user_ids[0])
                conv_b = create_conversation(s, user_id=user_ids[1])

                cfg_a = manager.build_owned_thread_config(
                    s, user_id=user_ids[0], conversation_id=conv_a.conversation_id
                )
                cfg_b = manager.build_owned_thread_config(
                    s, user_id=user_ids[1], conversation_id=conv_b.conversation_id
                )

                # Cross-user thread config denied before checkpoint load
                with pytest.raises(ConversationNotFoundError):
                    manager.build_owned_thread_config(
                        s, user_id=user_ids[1], conversation_id=conv_a.conversation_id
                    )

            # Turn 1 for User A (bearer token only in transient configurable, NEVER in state)
            init_a = build_initial_state(
                user_id=user_ids[0],
                conversation_id=conv_a.conversation_id,
                user_profile={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"},
                messages=[HumanMessage(content="Hello Genie")],
            )
            res_a1 = asyncio.run(
                manager.run_in_thread(
                    lambda: graph.invoke(
                        init_a,
                        config={
                            "configurable": {
                                **cfg_a["configurable"],
                                "bearer_token": fake_bearer,
                            }
                        },
                    )
                )
            )
            assert res_a1["workflow_status"] == "completed"
            assert len(res_a1["messages"]) == 1

            # Turn 2 resumes the same thread and verifies message reducer appends
            res_a2 = graph.invoke(
                {"messages": [HumanMessage(content="Second message")]},
                config=cfg_a,
            )
            assert res_a2["workflow_status"] == "completed"
            assert [m.content for m in res_a2["messages"]] == [
                "Hello Genie",
                "Second message",
            ]

            # User B's thread is completely isolated
            init_b = build_initial_state(
                user_id=user_ids[1],
                conversation_id=conv_b.conversation_id,
                messages=[HumanMessage(content="User B message")],
            )
            res_b = graph.invoke(init_b, config=cfg_b)
            assert [m.content for m in res_b["messages"]] == ["User B message"]

            # Verify persisted state matches & NO bearer token leaked into checkpoint tables
            snap_a = graph.get_state(cfg_a)
            assert len(snap_a.values["messages"]) == 2
            dsn = to_psycopg_dsn(test_database_url)
            with psycopg.connect(dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT checkpoint::text FROM {test_schema}.checkpoints"
                    )
                    rows = cur.fetchall()
                    assert rows
                    for (raw_json,) in rows:
                        assert fake_bearer not in raw_json
    finally:
        if user_ids:
            with session_factory() as cleanup:
                cleanup.execute(
                    delete(AgentConversation).where(AgentConversation.user_id.in_(user_ids))
                )
                cleanup.execute(delete(User).where(User.id.in_(user_ids)))
                cleanup.commit()
        with psycopg.connect(to_psycopg_dsn(test_database_url), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"DROP SCHEMA IF EXISTS {test_schema} CASCADE")
