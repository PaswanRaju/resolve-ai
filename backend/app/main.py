"""FastAPI entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.ai.embeddings import get_embedder
from app.ai.llm import get_llm
from app.config import get_settings
from app.db import Connections
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.routers import ask, health, search, tickets
from app.search.indexes import ensure_search_indexes

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    conns = Connections(settings)
    app.state.connections = conns
    repo = TicketRepository(conns.db)

    # Load the embedding model once (it takes a second or two), not per request.
    app.state.embedder = None
    try:
        app.state.embedder = get_embedder(settings)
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
    except Exception as exc:
        logger.warning("Could not create MongoDB indexes: %s", exc)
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
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router)
    app.include_router(tickets.router)
    app.include_router(search.router)
    app.include_router(ask.router)
    return app


app = create_app()
