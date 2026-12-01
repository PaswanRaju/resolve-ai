"""FastAPI dependencies: small functions that routes declare as parameters.

FastAPI calls them per request. In tests they can be overridden with app.dependency_overrides.
"""

from fastapi import HTTPException, Request, status

from app.ai.embeddings import Embedder
from app.ai.llm import LLM
from app.cache import Cache
from app.config import get_settings
from app.ratelimit import CostBreaker, RateLimiter
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.repositories.users import UserRepository
from app.worker.jobs import JobContext, JobRunner
from app.worker.queue import JobQueue


def get_ticket_repo(request: Request) -> TicketRepository:
    return TicketRepository(request.app.state.connections.db)


def get_suggestion_repo(request: Request) -> SuggestionRepository:
    return SuggestionRepository(request.app.state.connections.db)


def get_llm(request: Request) -> LLM:
    """The text-generation model set up at startup. 503 if it couldn't be set up."""
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "AI model not configured")
    return llm


def get_embedder(request: Request) -> Embedder:
    """The embedding model loaded at startup. 503 if it failed to load (for example offline)."""
    embedder = getattr(request.app.state, "embedder", None)
    if embedder is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Embedding model not loaded")
    return embedder


def get_optional_embedder(request: Request) -> Embedder | None:
    """For routes that should still work without embeddings (creating a ticket)."""
    return getattr(request.app.state, "embedder", None)


def get_user_repo(request: Request) -> UserRepository:
    return UserRepository(request.app.state.connections.db)


def get_cache(request: Request) -> Cache:
    return Cache(request.app.state.connections.redis)


def get_rate_limiter(request: Request) -> RateLimiter:
    return request.app.state.rate_limiter


def get_cost_breaker(request: Request) -> CostBreaker:
    return CostBreaker(request.app.state.connections.redis, get_settings().daily_ai_budget_usd)


def get_jobs(request: Request) -> JobRunner:
    conns = request.app.state.connections
    ctx = JobContext(
        TicketRepository(conns.db),
        getattr(request.app.state, "embedder", None),
        Cache(conns.redis),
    )
    return JobRunner(get_settings().background_jobs, JobQueue(conns.redis), ctx)
