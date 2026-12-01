"""The two search indexes on the tickets collection, created from code.

1. A Vector Search index on `embedding`: approximate nearest-neighbour search by meaning.
   `status`, `category` and `embedding_model` are "filter" fields, so a query can say
   "only resolved tickets embedded by this model" *before* the nearest-neighbour step.
2. An Atlas Search (full-text) index: BM25 keyword ranking with English stemming
   ("disconnects" matches "disconnecting"). It replaces the old regex search for ranking.

Creating them in code means local (Atlas Local in Docker), CI and Atlas in the cloud are set up
exactly the same way. Search indexes build in the background in a separate process (mongot), so
right after creation they aren't "queryable" yet; `wait_until_queryable` polls until they are.
"""

import asyncio
import logging
import time
from typing import Any

from pymongo.asynchronous.collection import AsyncCollection
from pymongo.errors import CollectionInvalid
from pymongo.operations import SearchIndexModel

logger = logging.getLogger(__name__)

VECTOR_INDEX = "tickets_vector"
TEXT_INDEX = "tickets_text"

_ENGLISH = {"type": "string", "analyzer": "lucene.english"}


def vector_index_definition(dimensions: int) -> dict[str, Any]:
    return {
        "fields": [
            {
                "type": "vector",
                "path": "embedding",
                "numDimensions": dimensions,
                "similarity": "cosine",
            },
            {"type": "filter", "path": "status"},
            {"type": "filter", "path": "category"},
            {"type": "filter", "path": "embedding_model"},
        ]
    }


def text_index_definition() -> dict[str, Any]:
    return {
        "mappings": {
            # dynamic False: only the fields listed here are indexed, which keeps the index small.
            "dynamic": False,
            "fields": {
                "short_description": _ENGLISH,
                "description": _ENGLISH,
                "configuration_item": _ENGLISH,
                "resolution_notes": _ENGLISH,
                "work_notes": {"type": "document", "fields": {"body": _ENGLISH}},
                "status": {"type": "token"},  # token = exact value, used as a filter
            },
        }
    }


async def ensure_search_indexes(collection: AsyncCollection, dimensions: int) -> None:
    """Create both indexes if they're missing. Safe to call on every startup."""
    try:  # search indexes need the collection to exist
        await collection.database.create_collection(collection.name)
    except CollectionInvalid:
        pass  # already exists

    existing = {ix["name"]: ix async for ix in await collection.list_search_indexes()}

    if VECTOR_INDEX not in existing:
        await collection.create_search_index(
            SearchIndexModel(
                vector_index_definition(dimensions), name=VECTOR_INDEX, type="vectorSearch"
            )
        )
    else:
        current = _vector_dimensions(existing[VECTOR_INDEX])
        if current != dimensions:
            logger.warning(
                "Vector index has %s dimensions but the embedding model makes %s. Rebuilding the "
                "index; run `python -m scripts.reembed --all` to re-embed every ticket.",
                current,
                dimensions,
            )
            await collection.update_search_index(VECTOR_INDEX, vector_index_definition(dimensions))

    if TEXT_INDEX not in existing:
        await collection.create_search_index(
            SearchIndexModel(text_index_definition(), name=TEXT_INDEX, type="search")
        )


def _vector_dimensions(index: dict[str, Any]) -> int | None:
    definition = index.get("latestDefinition") or index.get("definition") or {}
    for field in definition.get("fields", []):
        if field.get("type") == "vector":
            return field.get("numDimensions")
    return None


async def index_status(collection: AsyncCollection) -> dict[str, str]:
    """Each search index's status, for example {"tickets_vector": "READY"}. Missing ones say so."""
    found = {
        ix["name"]: ("READY" if ix.get("queryable") else ix.get("status", "PENDING"))
        async for ix in await collection.list_search_indexes()
    }
    return {name: found.get(name, "MISSING") for name in (VECTOR_INDEX, TEXT_INDEX)}


async def wait_until_queryable(collection: AsyncCollection, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while True:
        status = await index_status(collection)
        if all(s == "READY" for s in status.values()):
            return
        if time.monotonic() > deadline:
            raise TimeoutError(f"Search indexes not ready after {timeout:.0f}s: {status}")
        await asyncio.sleep(1)
