"""Database engine and session management."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    """Declarative base class shared by every ORM model."""


def make_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine suited to the database URL.

    SQLite engines allow cross-thread use, and in-memory SQLite shares one connection so the
    data survives across sessions. `postgres://` URLs are rewritten to the psycopg driver.

    Args:
        database_url: SQLAlchemy or Heroku-style database URL.

    Returns:
        The engine for that database.
    """
    if database_url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if database_url in ("sqlite://", "sqlite:///:memory:"):
            # One shared connection so an in-memory DB survives across sessions (tests).
            kwargs["poolclass"] = StaticPool
        return create_engine(database_url, **kwargs)
    # Render and Heroku-style URLs use the "postgres://" scheme.
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    return create_engine(database_url, pool_pre_ping=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory that does not autoflush or expire objects on commit.

    Args:
        engine: Engine the sessions are bound to.

    Returns:
        The session factory.
    """
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Yield one session and close it when the caller is done.

    The caller commits or rolls back; closing does neither.

    Args:
        factory: Session factory to draw the session from.

    Yields:
        An open session.
    """
    session = factory()
    try:
        yield session
    finally:
        session.close()
