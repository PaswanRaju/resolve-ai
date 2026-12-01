"""Similar-ticket search API.

POST /search                    free-text search over resolved tickets
GET  /tickets/{number}/similar  resolved tickets most similar to this one

Both take a `mode` (hybrid, vector or keyword), so the three can be compared side by side,
in the UI and in the evaluation script. Engineers and admins only: results show other people's
tickets. Results are cached in Redis for 5 minutes (see app/cache.py).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.ai.embeddings import Embedder
from app.auth.dependencies import Staff
from app.cache import Cache
from app.config import get_settings
from app.dependencies import get_cache, get_embedder, get_ticket_repo
from app.models.search import SearchMode, SearchRequest, SearchResults
from app.repositories.tickets import TicketRepository
from app.routers.tickets import TicketNumber
from app.search.hybrid import cached_search, problem_text

router = APIRouter(tags=["search"])

Repo = Annotated[TicketRepository, Depends(get_ticket_repo)]
Model = Annotated[Embedder, Depends(get_embedder)]
SearchCache = Annotated[Cache, Depends(get_cache)]


@router.post("/search")
async def search_tickets(
    req: SearchRequest, user: Staff, repo: Repo, embedder: Model, cache: SearchCache
) -> SearchResults:
    hits = await cached_search(
        cache,
        repo.tickets,
        embedder,
        text=req.q,
        mode=req.mode,
        k=req.k,
        ttl_s=get_settings().search_cache_ttl_s,
    )
    return SearchResults(mode=req.mode, hits=hits)


@router.get("/tickets/{number}/similar")
async def similar_tickets(
    number: TicketNumber,
    user: Staff,
    repo: Repo,
    embedder: Model,
    cache: SearchCache,
    k: Annotated[int, Query(ge=1, le=50)] = 5,
    mode: SearchMode = SearchMode.HYBRID,
) -> SearchResults:
    ticket = await repo.get_problem(number)
    if ticket is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ticket {number} not found")
    # Reuse the stored vector when it came from the current model; otherwise embed now.
    stored = ticket.get("embedding") if ticket.get("embedding_model") == embedder.model_id else None
    hits = await cached_search(
        cache,
        repo.tickets,
        embedder,
        text=problem_text(ticket),
        mode=mode,
        k=k,
        exclude=number,
        query_vector=stored,
        ttl_s=get_settings().search_cache_ttl_s,
    )
    return SearchResults(mode=mode, hits=hits)
