"""Ask AI API.

POST /tickets/{number}/ask          suggest a fix, citing similar resolved tickets
     ?mode=pipeline|agent           one model call, or let the model use read-only tools too
     ?stream=true                   Server-Sent Events: progress as it happens, then the answer
GET  /tickets/{number}/suggestions  earlier Ask AI answers for this ticket, newest first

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

from app.ai.agent import TicketNotFound, ask_ai
from app.ai.embeddings import Embedder
from app.ai.llm import LLM, LLMError, LLMRefusal
from app.ai.schemas import AskMode, Suggestion, SuggestionList
from app.config import get_settings
from app.dependencies import get_embedder, get_llm, get_suggestion_repo, get_ticket_repo
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.routers.tickets import TicketNumber

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ask-ai"])

Repo = Annotated[TicketRepository, Depends(get_ticket_repo)]
Suggestions = Annotated[SuggestionRepository, Depends(get_suggestion_repo)]
Model = Annotated[Embedder, Depends(get_embedder)]
Llm = Annotated[LLM, Depends(get_llm)]


def _error(exc: Exception, number: str) -> tuple[int, str]:
    """Map a failure to an HTTP status and message."""
    if isinstance(exc, TicketNotFound):
        return status.HTTP_404_NOT_FOUND, f"Ticket {number} not found"
    if isinstance(exc, LLMRefusal):
        return status.HTTP_422_UNPROCESSABLE_CONTENT, "The AI model declined to answer this ticket."
    if isinstance(exc, LLMError):
        # 502: our server is fine, the model behind it failed.
        return status.HTTP_502_BAD_GATEWAY, f"AI model error: {exc}"
    raise exc


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/tickets/{number}/ask", response_model=Suggestion)
async def ask(
    number: TicketNumber,
    repo: Repo,
    suggestions: Suggestions,
    embedder: Model,
    llm: Llm,
    mode: AskMode | None = None,
    stream: bool = False,
):
    settings = get_settings()
    run = {
        "tickets": repo,
        "suggestions": suggestions,
        "embedder": embedder,
        "llm": llm,
        "settings": settings,
        "mode": mode or AskMode(settings.ask_mode),
    }

    if not stream:
        try:
            return await ask_ai(number, **run)
        except (TicketNotFound, LLMError) as exc:
            code, detail = _error(exc, number)
            raise HTTPException(code, detail) from exc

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
        except (TicketNotFound, LLMError) as exc:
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
    suggestions: Suggestions,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SuggestionList:
    return SuggestionList(items=await suggestions.for_ticket(number, limit))
