"""Ask AI API.

POST /tickets/{number}/ask          suggest a fix, citing similar resolved tickets
GET  /tickets/{number}/suggestions  earlier Ask AI answers for this ticket, newest first

Nothing here writes to the ticket itself: an engineer reads the suggestion and decides what to
copy into a work note. The model only ever reads data.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.ai.agent import TicketNotFound, ask_ai
from app.ai.embeddings import Embedder
from app.ai.llm import LLM, LLMError, LLMRefusal
from app.ai.schemas import Suggestion, SuggestionList
from app.config import get_settings
from app.dependencies import get_embedder, get_llm, get_suggestion_repo, get_ticket_repo
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.routers.tickets import TicketNumber

router = APIRouter(tags=["ask-ai"])

Repo = Annotated[TicketRepository, Depends(get_ticket_repo)]
Suggestions = Annotated[SuggestionRepository, Depends(get_suggestion_repo)]
Model = Annotated[Embedder, Depends(get_embedder)]
Llm = Annotated[LLM, Depends(get_llm)]


@router.post("/tickets/{number}/ask")
async def ask(
    number: TicketNumber, repo: Repo, suggestions: Suggestions, embedder: Model, llm: Llm
) -> Suggestion:
    try:
        return await ask_ai(
            number,
            tickets=repo,
            suggestions=suggestions,
            embedder=embedder,
            llm=llm,
            settings=get_settings(),
        )
    except TicketNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ticket {number} not found") from exc
    except LLMRefusal as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "The AI model declined to answer this ticket."
        ) from exc
    except LLMError as exc:
        # 502: our server is fine, the model behind it failed.
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"AI model error: {exc}") from exc


@router.get("/tickets/{number}/suggestions")
async def list_suggestions(
    number: TicketNumber,
    suggestions: Suggestions,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SuggestionList:
    return SuggestionList(items=await suggestions.for_ticket(number, limit))
