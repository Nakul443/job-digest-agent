"""Database engine and session management."""

"""
1. Initializes module-level `_engine` and `_session_factory` caches
    and pulls `get_settings()` from `jobagent.config`.
2. `get_engine()` returns a custom `create_engine(database_url)` if passed,
    otherwise lazily creates and caches the singleton engine.
3. `get_session_factory()` builds a one-off `sessionmaker`
    for an explicit `engine`,
    or lazily caches the default factory bound to `get_engine()`.
4. `get_db_session()` instantiates a `Session` from the chosen/cached factory
    and yields it inside a `try/finally` block.
5. `finally` always closes the session when the `with` block exits (even on exceptions).

"""

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from jobagent.config import get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine(database_url: str | None = None) -> Engine:
    """Get or create the SQLAlchemy engine."""
    global _engine
    if database_url:
        return create_engine(database_url)
    if _engine is None:
        _engine = create_engine(get_settings().DATABASE_URL)
    return _engine


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Get or create the session factory."""
    global _session_factory
    if engine is not None:
        return sessionmaker(bind=engine, autoflush=False, autocommit=False)
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(), autoflush=False, autocommit=False
        )
    return _session_factory


@contextmanager
def get_db_session(engine: Engine | None = None) -> Generator[Session, None, None]:
    """Context manager providing a database session that is always closed afterward."""
    factory = get_session_factory(engine)
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()
