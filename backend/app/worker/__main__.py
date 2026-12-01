"""The worker process: python -m app.worker

Same Docker image as the backend, different command, so there's nothing extra to build.
Stops cleanly on Ctrl+C or `docker compose stop` (SIGTERM): the job in progress finishes first.
"""

import asyncio
import logging
import signal

from app.ai.embeddings import get_embedder
from app.cache import Cache, CachedEmbedder
from app.config import get_settings
from app.db import Connections
from app.logs import setup_logging
from app.repositories.tickets import TicketRepository
from app.worker.jobs import JobContext, handlers
from app.worker.queue import Worker

logger = logging.getLogger("app.worker")


async def main() -> None:
    settings = get_settings()
    setup_logging()
    conns = Connections(settings)
    embedder = CachedEmbedder(get_embedder(settings), conns.redis, settings.embedding_cache_ttl_s)
    ctx = JobContext(TicketRepository(conns.db), embedder, Cache(conns.redis))
    worker = Worker(
        conns.redis,
        handlers(ctx),
        max_attempts=settings.job_max_attempts,
        retry_after_ms=settings.job_retry_after_ms,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        await worker.run(stop)
    finally:
        await conns.close()
        logger.info("Worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
