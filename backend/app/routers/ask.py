"""Ask AI API.

POST /tickets/{number}/ask          suggest a fix, citing similar resolved tickets
     ?mode=pipeline|agent           one model call, or let the model use read-only tools too
     ?stream=true                   Server-Sent Events: progress as it happens, then the answer
     ?fresh=true                    skip the answer cache ("Ask again")
GET  /tickets/{number}/suggestions  earlier Ask AI answers for this ticket, newest first

Engineers and admins only. Each user gets ASK_PER_MINUTE and ASK_PER_DAY asks (429 with a
Retry-After header after that), and the whole app stops calling the model once today's
estimated cost passes DAILY_AI_BUDGET_USD (see app/ratelimit.py).

Nothing here writes to the ticket itself: an engineer reads the suggestion and decides what to
copy into a work note. The model only ever reads data.

Streaming uses Server-Sent Events (SSE): a normal HTTP response that stays open and sends
`event: <name>` / `data: <json>` blocks as they happen. Events, in order:
  status       {"message": "Searching similar resolved tickets"} and similar
  tool         {"name": "search_tickets", "arguments": {...}}   (agent mode)
  tool_result  {"name": "search_tickets", "summary": "found 5 tickets"}
  suggestion   the full answer (same JSON as the non-streaming response), last
  error        {"status": 502, "detail": "..."} instead of a suggestion
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError

from app.ai.agent import TicketNotFound, ask_ai
from app.ai.embeddings import Embedder
from app.ai.llm import LLM, LLMError, LLMRefusal
from app.ai.schemas import AskMode, Suggestion, SuggestionList
from app.auth.dependencies import Staff
from app.cache import Cache
from app.config import get_settings
from app.dependencies import (
    get_cache,
    get_cost_breaker,
    get_embedder,
    get_llm,
    get_rate_limiter,
    get_suggestion_repo,
    get_ticket_repo,
)
from app.ratelimit import CostBreaker, Limit, RateLimited, RateLimiter
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.routers.tickets import TicketNumber

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ask-ai"])

Repo = Annotated[TicketRepository, Depends(get_ticket_repo)]
Suggestions = Annotated[SuggestionRepository, Depends(get_suggestion_repo)]
Model = Annotated[Embedder, Depends(get_embedder)]
Llm = Annotated[LLM, Depends(get_llm)]
Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]
Breaker = Annotated[CostBreaker, Depends(get_cost_breaker)]
AnswerCache = Annotated[Cache, Depends(get_cache)]


def _error(exc: Exception, number: str) -> tuple[int, str]:
    """Map a failure to an HTTP status and message."""
    if isinstance(exc, RateLimited):  # includes BudgetExceeded
        return status.HTTP_429_TOO_MANY_REQUESTS, str(exc)
    if isinstance(exc, RedisError):
        # Without Redis we can't enforce the limits or the budget, so we don't call the model.
        return status.HTTP_503_SERVICE_UNAVAILABLE, "Ask AI is unavailable right now"
    if isinstance(exc, TicketNotFound):
        return status.HTTP_404_NOT_FOUND, f"Ticket {number} not found"
    if isinstance(exc, LLMRefusal):
        return status.HTTP_422_UNPROCESSABLE_CONTENT, "The AI model declined to answer this ticket."
    if isinstance(exc, LLMError):
        # 502: our server is fine, the model behind it failed.
        return status.HTTP_502_BAD_GATEWAY, f"AI model error: {exc}"
    raise exc


def _http_error(exc: Exception, number: str) -> HTTPException:
    code, detail = _error(exc, number)
    headers = {"Retry-After": str(exc.retry_after_s)} if isinstance(exc, RateLimited) else None
    return HTTPException(code, detail, headers=headers)


HANDLED = (TicketNotFound, LLMError, RateLimited, RedisError)


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/tickets/{number}/ask", response_model=Suggestion)
async def ask(
    number: TicketNumber,
    user: Staff,
    repo: Repo,
    suggestions: Suggestions,
    embedder: Model,
    llm: Llm,
    limiter: Limiter,
    breaker: Breaker,
    cache: AnswerCache,
    mode: AskMode | None = None,
    stream: bool = False,
    fresh: bool = False,
):
    settings = get_settings()
    # Checked before any work starts, so a limited request is a plain 429 even when streaming.
    limits = [
        Limit(settings.ask_per_minute, 60, "minute"),
        Limit(settings.ask_per_day, 24 * 3600, "day"),
    ]
    try:
        await limiter.hit("ask", user.username, limits)
    except (RateLimited, RedisError) as exc:
        raise _http_error(exc, number) from exc

    run = {
        "tickets": repo,
        "suggestions": suggestions,
        "embedder": embedder,
        "llm": llm,
        "settings": settings,
        "mode": mode or AskMode(settings.ask_mode),
        "cache": cache,
        "breaker": breaker,
        "fresh": fresh,
    }

    if not stream:
        try:
            return await ask_ai(number, **run)
        except HANDLED as exc:
            raise _http_error(exc, number) from exc

    # Check the ticket first, so a wrong number is a plain 404 rather than an error event.
    if await repo.get(number) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ticket {number} not found")

    queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()

    async def emit(event: str, data: dict[str, Any]) -> None:
        await queue.put((event, data))

    async def work() -> None:
        try:
            suggestion = await ask_ai(number, **run, emit=emit)
            await queue.put(("suggestion", suggestion.model_dump(mode="json")))
        except HANDLED as exc:
            code, detail = _error(exc, number)
            await queue.put(("error", {"status": code, "detail": detail}))
        except Exception:
            logger.exception("Ask AI failed for %s", number)
            await queue.put(("error", {"status": 500, "detail": "Internal error"}))
        finally:
            await queue.put(None)  # end of stream

    async def events() -> AsyncIterator[str]:
        task = asyncio.create_task(work())
        try:
            while (item := await queue.get()) is not None:
                yield _sse(*item)
        finally:
            # If the browser goes away mid-answer, stop working on it.
            if not task.done():
                task.cancel()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        # no-cache and no proxy buffering, so each event reaches the browser straight away.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/tickets/{number}/suggestions")
async def list_suggestions(
    number: TicketNumber,
    user: Staff,
    suggestions: Suggestions,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SuggestionList:
    return SuggestionList(items=await suggestions.for_ticket(number, limit))
