"""Load generated tickets (JSONL) into MongoDB through TicketRepository.bulk_insert().

    python -m seed.load data/tickets.jsonl --replace

--replace first deletes earlier synthetic tickets (source = "synthetic"), so running the seed
twice doesn't double the data. Tickets opened in the app are never touched.
Uses MONGO_URI and MONGO_DB like the app does.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

from pymongo import AsyncMongoClient

from app.config import get_settings
from app.repositories.tickets import TicketRepository

BATCH_SIZE = 500


async def load(path: Path, replace: bool, batch_size: int = BATCH_SIZE) -> int:
    settings = get_settings()
    client: AsyncMongoClient = AsyncMongoClient(settings.mongo_uri, serverSelectionTimeoutMS=5000)
    try:
        repo = TicketRepository(client[settings.mongo_db])
        await repo.ensure_indexes()
        if replace:
            deleted = await repo.tickets.delete_many({"source": "synthetic"})
            print(f"Deleted {deleted.deleted_count} earlier synthetic tickets")

        total = 0
        batch: list[dict[str, Any]] = []
        with path.open() as f:
            for line in f:
                batch.append(json.loads(line))
                if len(batch) == batch_size:
                    total += len(await repo.bulk_insert(batch))
                    batch = []
        if batch:
            total += len(await repo.bulk_insert(batch))
        return total
    finally:
        await client.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Load generated tickets into MongoDB.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--replace", action="store_true", help="delete old synthetic tickets")
    args = parser.parse_args(argv)

    start = time.perf_counter()
    count = asyncio.run(load(args.file, args.replace))
    print(f"Loaded {count} tickets in {time.perf_counter() - start:.1f}s")


if __name__ == "__main__":
    main()
