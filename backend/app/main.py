"""FastAPI entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.ai.embeddings import get_embedder
from app.ai.llm import get_llm
from app.auth.tokens import TokenSigner
from app.cache import CachedEmbedder
from app.config import get_settings
from app.db import Connections
from app.logs import add_request_logging, setup_logging
from app.ratelimit import RateLimiter
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.repositories.users import UserRepository
from app.routers import admin, ask, auth, feedback, health, search, tickets
from app.search.indexes import ensure_search_indexes

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    conns = Connections(settings)
    app.state.connections = conns
    repo = TicketRepository(conns.db)
    app.state.signer = TokenSigner(settings.jwt_secret, settings.jwt_ttl_minutes)
    if app.state.signer.generated_secret:
        logger.warning("JWT_SECRET is not set: using a random one, so logins end on restart")
    app.state.rate_limiter = RateLimiter(conns.redis)

    # Load the embedding model once (it takes a second or two), not per request.
    app.state.embedder = None
    try:
        # Wrapped in the Redis embedding cache: the same text is never embedded twice.
        app.state.embedder = CachedEmbedder(
            get_embedder(settings), conns.redis, settings.embedding_cache_ttl_s
        )
    except Exception as exc:  # the ticket API still works; search answers 503
        logger.warning("Could not load the embedding model: %s", exc)

    # The text-generation model for Ask AI. Creating the client doesn't call the model, so this
    # only fails on a bad setting; the rest of the app keeps working and /ask answers 503.
    app.state.llm = None
    try:
        app.state.llm = get_llm(settings)
    except Exception as exc:
        logger.warning("Could not set up the LLM: %s", exc)

    # If anything here fails, keep starting so /health still answers; /health/ready shows why.
    try:
        await repo.ensure_indexes()
        await SuggestionRepository(conns.db).ensure_indexes()
        users = UserRepository(conns.db)
        await users.ensure_indexes()
        await users.ensure_demo_users(settings)
    except Exception as exc:
        logger.warning("Could not set up MongoDB (indexes, demo users): %s", exc)
    if settings.create_search_indexes and app.state.embedder is not None:
        try:
            # Doesn't wait for the build: /health/ready reports "building" until they're ready.
            await ensure_search_indexes(repo.tickets, app.state.embedder.dimensions)
        except Exception as exc:
            logger.warning("Could not create search indexes: %s", exc)
    yield
    if hasattr(app.state.llm, "aclose"):
        await app.state.llm.aclose()
    await app.state.connections.close()


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging()
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    add_request_logging(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(tickets.router)
    app.include_router(search.router)
    app.include_router(ask.router)
    app.include_router(feedback.router)
    app.include_router(admin.router)
    return app


app = create_app()
