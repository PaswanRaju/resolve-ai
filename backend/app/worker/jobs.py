"""The jobs the worker runs, and how the API hands them over.

embed_ticket: embed a ticket's problem text and store the vector. Sent when a ticket is opened,
              its problem text changes, or it's resolved. On resolve it also bumps the search
              generation (app/cache.py), so cached searches are dropped and the new fix shows up
              in the very next search: "today's fix is searchable today".

Re-embedding on resolve looks wasteful (the problem text didn't change), but the embedding
cache answers it from Redis without running the model, and it repairs tickets whose first
embedding failed.
"""

import logging
from dataclasses import dataclass

from fastapi import BackgroundTasks

from app.ai.embeddings import Embedder
from app.cache import Cache
from app.repositories.tickets import TicketRepository
from app.search.embedding import embed_one
from app.worker.queue import Handler, JobQueue

logger = logging.getLogger(__name__)


@dataclass
class JobContext:
    tickets: TicketRepository
    embedder: Embedder | None
    cache: Cache | None


def handlers(ctx: JobContext) -> dict[str, Handler]:
    async def embed_ticket(number: str, bump_search: bool = False) -> None:
        if ctx.embedder is None:
            raise RuntimeError("No embedding model loaded")
        found = await embed_one(ctx.tickets, ctx.embedder, number)
        if found and bump_search and ctx.cache is not None:
            await ctx.cache.bump_search_generation()

    return {"embed_ticket": embed_ticket}


class JobRunner:
    """What routes use to start background work.

    mode "redis":  add the job to the Redis stream; the worker container runs it. If Redis is
                   down, fall back to running it in this process after the response.
    mode "inline": always run it in this process after the response (tests, or running the
                   backend without a worker).
    """

    def __init__(self, mode: str, queue: JobQueue, ctx: JobContext) -> None:
        self.mode = mode
        self.queue = queue
        self.handlers = handlers(ctx)

    async def submit(self, background: BackgroundTasks, kind: str, **payload) -> None:
        if self.mode == "redis":
            try:
                await self.queue.enqueue(kind, **payload)
                return
            except Exception as exc:
                logger.warning("Job queue unavailable, running %s in-process: %s", kind, exc)
        background.add_task(self._run_inline, kind, payload)

    async def _run_inline(self, kind: str, payload: dict) -> None:
        try:
            await self.handlers[kind](**payload)
        except Exception:
            logger.exception("Background job %s failed", kind)
