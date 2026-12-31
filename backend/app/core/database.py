"""SQLAlchemy 2.x engine, session factory, and FastAPI session dependency."""

import logging
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings, normalize_database_url
from app.core.observability import get_metrics_registry

logger = logging.getLogger(__name__)

SessionProvider = Callable[[], AbstractContextManager[Session]]


def _extract_sql_operation(statement: str | None) -> str:
    """Extract only the leading SQL verb (never logs query literals or parameters)."""
    if not statement:
        return "OTHER"
    first = statement.lstrip().split(None, 1)[0].upper()
    return first if first in ("SELECT", "INSERT", "UPDATE", "DELETE") else "OTHER"


def attach_slow_query_logging(
    engine: Engine,
    *,
    threshold_ms: float = 250.0,
) -> None:
    """Attach safe cursor-timing hooks logging only SQL verb + duration (never params)."""
    if getattr(engine, "_twiggy_slow_query_hooked", False):
        return

    @event.listens_for(engine, "before_cursor_execute")
    def _before_cursor_execute(
        _conn, _cursor, _statement, _parameters, context, _executemany
    ) -> None:
        context._twiggy_query_start = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _after_cursor_execute(
        _conn, _cursor, statement, _parameters, context, _executemany
    ) -> None:
        start = getattr(context, "_twiggy_query_start", None)
        if start is None:
            return
        duration_ms = (time.perf_counter() - start) * 1000.0
        if duration_ms >= threshold_ms:
            op = _extract_sql_operation(statement)
            get_metrics_registry().record_db_slow_query(operation=op)
            logger.warning(
                "db_slow_query",
                extra={
                    "event": "db_slow_query",
                    "duration_ms": round(duration_ms, 2),
                },
            )

    engine._twiggy_slow_query_hooked = True  # type: ignore[attr-defined]


def create_db_engine(
    database_url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 10,
    pool_timeout: int = 30,
    pool_recycle: int = 1800,
    connect_timeout_seconds: int = 10,
    statement_timeout_ms: int = 30_000,
    slow_query_threshold_ms: float = 250.0,
    echo: bool = False,
) -> Engine:
    """Create a configured SQLAlchemy 2.x engine with timeouts and slow-query observability."""
    normalized_url = normalize_database_url(database_url)
    connect_args: dict[str, object] = {}
    if normalized_url.startswith("postgresql"):
        connect_args = {
            "connect_timeout": int(connect_timeout_seconds),
            "options": f"-c statement_timeout={int(statement_timeout_ms)}",
        }
    engine = create_engine(
        normalized_url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=pool_timeout,
        pool_recycle=pool_recycle,
        connect_args=connect_args,
        echo=echo,
        future=True,
    )
    attach_slow_query_logging(engine, threshold_ms=slow_query_threshold_ms)
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a SQLAlchemy 2.x session factory bound to the given engine."""
    return sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the process-wide SQLAlchemy engine built from settings."""
    settings: Settings = get_settings()
    return create_db_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        connect_timeout_seconds=settings.db_connect_timeout_seconds,
        statement_timeout_ms=settings.db_statement_timeout_ms,
        slow_query_threshold_ms=settings.db_slow_query_threshold_ms,
        echo=settings.db_echo,
    )


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return the process-wide sessionmaker bound to `get_engine()`."""
    return create_session_factory(get_engine())


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session with guaranteed cleanup."""
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def make_db_session_provider(
    get_override_provider: Callable[
        [], Callable[[], Generator[Session, None, None]] | None
    ]
    | None = None,
) -> SessionProvider:
    """Create a short-lived DB session context manager backed by `get_db`.

    Guarantees exception propagation (`gen.throw(exc)` so rollback handlers run)
    and deterministic generator cleanup (`gen.close()`) on every exit path.
    When attached to a FastAPI app, `get_override_provider` allows tests to
    override `app.dependency_overrides[get_db]` consistently across REST, MCP,
    and LangGraph vault operations.
    """

    @contextmanager
    def _session_scope() -> Generator[Session, None, None]:
        override = (
            get_override_provider() if get_override_provider is not None else None
        )
        generator_fn = override if override is not None else get_db
        gen = generator_fn()
        try:
            session = next(gen)
        except StopIteration as exc:
            gen.close()
            raise RuntimeError(
                "Database session provider did not yield a session."
            ) from exc

        try:
            yield session
        except BaseException as exc:
            try:
                gen.throw(exc)
            except StopIteration:
                pass
            finally:
                gen.close()
            raise
        else:
            try:
                next(gen)
            except StopIteration:
                pass
            finally:
                gen.close()

    return _session_scope


def check_database_connection(
    session: Session | None = None,
    *,
    timeout_ms: int = 2000,
) -> bool:
    """Execute a bounded `SELECT 1` probe without leaking errors or secrets."""
    try:
        if session is not None:
            try:
                session.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
            except Exception:
                # Non-PostgreSQL test doubles / mocked sessions skip SET LOCAL safely.
                pass
            session.execute(text("SELECT 1"))
            return True
        with get_engine().connect() as conn:
            conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
            conn.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError:
        return False
    except Exception:
        return False
