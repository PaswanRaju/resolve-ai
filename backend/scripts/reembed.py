"""Backfill or rebuild ticket embeddings, and make sure the search indexes exist.

    python -m scripts.reembed          embed tickets that have no vector from the current model
    python -m scripts.reembed --all    re-embed every ticket (after switching models)

`make seed` runs this after loading the synthetic tickets. Uses the same settings as the app
(MONGO_URI, MONGO_DB, EMBEDDING_PROVIDER).
"""

import argparse
import asyncio
import time

from pymongo import AsyncMongoClient

from app.ai.embeddings import get_embedder
from app.config import get_settings
from app.repositories.tickets import TicketRepository
from app.search.embedding import embed_missing
from app.search.indexes import ensure_search_indexes, wait_until_queryable


async def reembed(everything: bool) -> int:
    settings = get_settings()
    embedder = get_embedder(settings)
    print(f"Embedding model: {embedder.model_id} ({embedder.dimensions} dimensions)")
    client: AsyncMongoClient = AsyncMongoClient(settings.mongo_uri, serverSelectionTimeoutMS=5000)
    try:
        repo = TicketRepository(client[settings.mongo_db])
        await ensure_search_indexes(repo.tickets, embedder.dimensions)
        count = await embed_missing(repo, embedder, everything)
        print("Waiting for the search indexes to be ready...")
        await wait_until_queryable(repo.tickets)
        return count
    finally:
        await client.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Embed tickets for similar-ticket search.")
    parser.add_argument("--all", action="store_true", help="re-embed every ticket")
    args = parser.parse_args(argv)

    start = time.perf_counter()
    count = asyncio.run(reembed(args.all))
    print(f"Embedded {count} tickets in {time.perf_counter() - start:.1f}s")


if __name__ == "__main__":
    main()
