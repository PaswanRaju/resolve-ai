"""Keeping ticket embeddings up to date.

embed_one:    one ticket. Raises on failure, so the background worker can retry it
              (app/worker/jobs.py runs it after a ticket is created, changed or resolved).
embed_ticket: the same, but logs instead of raising. Used as an in-process FastAPI background
              task when the Redis job queue isn't available.
embed_missing: every ticket without an embedding from the current model. Used by the backfill
               script after seeding, and after switching embedding models.
"""

import logging

from app.ai.embeddings import Embedder
from app.repositories.tickets import TicketRepository
from app.search.hybrid import problem_text

logger = logging.getLogger(__name__)

BATCH_SIZE = 256


async def embed_one(repo: TicketRepository, embedder: Embedder, number: str) -> bool:
    """Embed one ticket's problem text. Returns False if the ticket doesn't exist."""
    ticket = await repo.get_problem(number)
    if ticket is None:
        return False
    [vector] = await embedder.embed([problem_text(ticket)])
    await repo.set_embedding(number, vector, embedder.model_id)
    return True


async def embed_ticket(repo: TicketRepository, embedder: Embedder, number: str) -> None:
    try:
        await embed_one(repo, embedder, number)
    except Exception:  # a failed embedding must never break the ticket workflow
        logger.exception("Could not embed ticket %s; run scripts.reembed to retry", number)


async def embed_missing(
    repo: TicketRepository, embedder: Embedder, everything: bool = False
) -> int:
    """Embed tickets in batches (the model is much faster on 256 texts than on 1 at a time)."""
    # Read the list first (only problem text, a few hundred KB) instead of updating documents
    # while a cursor over them is still open.
    tickets = await repo.needing_embedding(embedder.model_id, everything).to_list()
    for start in range(0, len(tickets), BATCH_SIZE):
        batch = tickets[start : start + BATCH_SIZE]
        vectors = await embedder.embed([problem_text(t) for t in batch])
        await repo.set_embeddings(
            [(t["number"], v) for t, v in zip(batch, vectors, strict=True)], embedder.model_id
        )
    return len(tickets)
