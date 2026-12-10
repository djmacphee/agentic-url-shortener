"""Application factory.

    uvicorn shortener.app:app --reload
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.orm import Session

from shortener.api.routes import router
from shortener.config import Settings
from shortener.db import Base, make_engine, make_session_factory, session_scope
from shortener.middleware.rate_limit import TokenBucketLimiter


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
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
        return session_scope(factory)

    app.state.session_scope = scope
    app.include_router(router)
    return app


app = create_app()
