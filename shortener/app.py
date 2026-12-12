"""Application factory.

Run with `uvicorn shortener.app:app --reload`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.orm import Session

from shortener.api.routes import router
from shortener.config import Settings
from shortener.db import Base, make_engine, make_session_factory, session_scope
from shortener.middleware.rate_limit import TokenBucketLimiter
from shortener.web import web_router


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build a FastAPI application wired to its own database engine and rate limiter.

    Each call creates a new engine, session factory and limiter, so tests can run isolated
    instances. The schema is created on application startup (lifespan), not here.

    Args:
        settings: Service settings. Read from the environment when omitted.

    Returns:
        The configured application with the router included and `settings`, `engine`,
        `limiter` and `session_scope` stored on `app.state`.
    """
    settings = settings or Settings()
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        """Create the database schema on startup and dispose the engine on shutdown.

        Yields:
            Nothing; control returns to FastAPI while the application serves requests.
        """
        # Creating the schema at startup is fine for a prototype; production uses migrations.
        Base.metadata.create_all(engine)
        yield
        engine.dispose()

    app = FastAPI(
        title="URL Shortener",
        version="1.0.0",
        description="Shorten URLs, redirect, and report click analytics.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.limiter = TokenBucketLimiter(settings.rate_limit_per_minute)

    def scope() -> Iterator[Session]:
        """Return a generator that yields one database session and closes it afterwards.

        Returns:
            The generator produced by `session_scope` for this application's factory.
        """
        return session_scope(factory)

    app.state.session_scope = scope
    app.include_router(web_router)
    app.include_router(router)
    return app


app = create_app()
