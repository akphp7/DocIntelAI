"""SQLAlchemy engine and session factory for direct Postgres access."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, _session_factory
    if _engine is None:
        _engine = create_engine(
            settings.sqlalchemy_database_url,
            # Generous timeout for high-latency connections (e.g. from India to Sydney pooler)
            connect_args={"connect_timeout": 60},
            # Verify connections before using them (detects stale/dropped connections)
            pool_pre_ping=True,
            # Recycle connections every 5 minutes to avoid silent stale connections
            pool_recycle=300,
        )
        _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


@contextmanager
def get_session() -> Iterator[Session]:
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    session = _session_factory()
    try:
        yield session
    finally:
        session.close()
