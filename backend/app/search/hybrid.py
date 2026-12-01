"""Similar-ticket search: vector search, keyword search, and the two merged (hybrid).

Why both? Vectors are good at meaning ("GP keeps kicking me out" is close to "VPN disconnects")
and bad at exact tokens (an error code like 0x80070005, a server name). BM25 keyword search is
the opposite. Hybrid search runs both and merges the two ranked lists.

The merge is Reciprocal Rank Fusion (RRF): a ticket at rank r in a list gets 1 / (60 + r) from
that list, and a ticket's scores from both lists are added. It uses ranks, not raw scores,
because a cosine score of 0.83 and a BM25 score of 14.2 aren't on the same scale. 60 is the
constant from the original RRF paper (Cormack et al., 2009); it stops the top few ranks from
dominating.

Only resolved or closed tickets are searched: they're the ones with a known fix.
"""

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from pymongo.asynchronous.collection import AsyncCollection

from app.ai.embeddings import Embedder
from app.cache import Cache
from app.models.search import SearchHit, SearchMode
from app.models.ticket import Status
from app.search.indexes import TEXT_INDEX, VECTOR_INDEX

RRF_K = 60
FUSION_DEPTH = 50  # how many results each search contributes to the hybrid merge
CANDIDATES_PER_RESULT = 20  # numCandidates = 20 x limit, the usual starting point for ANN search
SEARCHABLE = [Status.RESOLVED.value, Status.CLOSED.value]
TEXT_FIELDS = [
    "short_description",
    "description",
    "configuration_item",
    "resolution_notes",
    "work_notes.body",
]

# Fields a hit needs. Never the embedding (1,500 to 8,000 bytes each) or the hidden labels.
HIT_FIELDS = {
    "_id": 0,
    "number": 1,
    "short_description": 1,
    "category": 1,
    "configuration_item": 1,
    "status": 1,
    "resolution_notes": 1,
    "resolved_at": 1,
}


def problem_text(ticket: Mapping[str, Any]) -> str:
    """The text we embed for a ticket: the *problem*, not the fix.

    A new ticket only has a problem description, so we compare problem to problem.
    The fix (work notes, resolution) is what we read after we've found the ticket.
    """
    parts = [ticket.get("short_description", ""), ticket.get("description", "")]
    category = ticket.get("category")
    if ticket.get("subcategory"):
        category = f"{category} / {ticket['subcategory']}"
    if category:
        parts.append(f"Category: {category}")
    if ticket.get("configuration_item"):
        parts.append(f"Configuration item: {ticket['configuration_item']}")
    return "\n".join(p for p in parts if p)


def rrf(ranked_lists: Mapping[str, Sequence[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion. Takes {list name: ids, best first}; returns (id, score), best first.

    Ties keep the order in which ids were first seen, so the result is deterministic.
    """
    scores: dict[str, float] = {}
    for ids in ranked_lists.values():
        for rank, doc_id in enumerate(ids, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


async def vector_search(
    collection: AsyncCollection,
    query_vector: Sequence[float],
    model_id: str,
    limit: int,
    exclude: str | None = None,
) -> list[dict[str, Any]]:
    fetch = limit + (1 if exclude else 0)
    pipeline = [
        {
            "$vectorSearch": {
                "index": VECTOR_INDEX,
                "path": "embedding",
                "queryVector": list(query_vector),
                "numCandidates": min(10_000, fetch * CANDIDATES_PER_RESULT),
                "limit": fetch,
                # Pre-filter: applied before the nearest-neighbour search, not after it.
                # embedding_model: never compare vectors from two different models.
                "filter": {
                    "$and": [
                        {"status": {"$in": SEARCHABLE}},
                        {"embedding_model": {"$eq": model_id}},
                    ]
                },
            }
        },
        {"$project": {**HIT_FIELDS, "score": {"$meta": "vectorSearchScore"}}},
    ]
    docs = [doc async for doc in await collection.aggregate(pipeline)]
    return [d for d in docs if d["number"] != exclude][:limit]


async def keyword_search(
    collection: AsyncCollection, text: str, limit: int, exclude: str | None = None
) -> list[dict[str, Any]]:
    fetch = limit + (1 if exclude else 0)
    pipeline = [
        {
            "$search": {
                "index": TEXT_INDEX,
                "compound": {
                    "must": [{"text": {"query": text, "path": TEXT_FIELDS}}],
                    "filter": [{"in": {"path": "status", "value": SEARCHABLE}}],
                },
            }
        },
        {"$limit": fetch},
        {"$project": {**HIT_FIELDS, "score": {"$meta": "searchScore"}}},
    ]
    docs = [doc async for doc in await collection.aggregate(pipeline)]
    return [d for d in docs if d["number"] != exclude][:limit]


def cosine_from_score(vector_search_score: float) -> float:
    """Atlas reports cosine matches as (1 + cosine) / 2, so that scores fall between 0 and 1.
    Undo that to get the plain cosine similarity back (1 = same direction, 0 = unrelated)."""
    return 2 * vector_search_score - 1


def _hit(
    doc: Mapping[str, Any], score: float, cosine: float | None = None, **ranks: int | None
) -> SearchHit:
    found_by = [SearchMode(name) for name in ("vector", "keyword") if ranks.get(f"{name}_rank")]
    fields = {k: v for k, v in doc.items() if k != "score"}
    return SearchHit(**fields, score=score, cosine=cosine, found_by=found_by, **ranks)


async def search(
    collection: AsyncCollection,
    embedder: Embedder,
    *,
    text: str,
    mode: SearchMode = SearchMode.HYBRID,
    k: int = 10,
    exclude: str | None = None,
    query_vector: Sequence[float] | None = None,
) -> list[SearchHit]:
    """Find the k most similar resolved tickets to `text`.

    query_vector: pass a ticket's stored embedding to skip embedding `text` again.
    exclude: a ticket number to leave out (the ticket you're looking at).
    """

    async def vectors(limit: int) -> list[dict[str, Any]]:
        vector = query_vector
        if vector is None:
            vector = (await embedder.embed([text]))[0]
        return await vector_search(collection, vector, embedder.model_id, limit, exclude)

    if mode == SearchMode.VECTOR:
        docs = await vectors(k)
        return [
            _hit(d, d["score"], cosine_from_score(d["score"]), vector_rank=i)
            for i, d in enumerate(docs, start=1)
        ]

    if mode == SearchMode.KEYWORD:
        docs = await keyword_search(collection, text, k, exclude)
        return [_hit(d, d["score"], keyword_rank=i) for i, d in enumerate(docs, start=1)]

    depth = max(FUSION_DEPTH, k)
    vector_docs, keyword_docs = await asyncio.gather(
        vectors(depth), keyword_search(collection, text, depth, exclude)
    )
    vector_ranks = {d["number"]: i for i, d in enumerate(vector_docs, start=1)}
    cosines = {d["number"]: cosine_from_score(d["score"]) for d in vector_docs}
    keyword_ranks = {d["number"]: i for i, d in enumerate(keyword_docs, start=1)}
    docs = {d["number"]: d for d in [*keyword_docs, *vector_docs]}
    fused = rrf({"vector": list(vector_ranks), "keyword": list(keyword_ranks)})
    return [
        _hit(
            docs[number],
            score,
            cosines.get(number),
            vector_rank=vector_ranks.get(number),
            keyword_rank=keyword_ranks.get(number),
        )
        for number, score in fused[:k]
    ]


async def cached_search(
    cache: Cache | None,
    collection: AsyncCollection,
    embedder: Embedder,
    *,
    text: str,
    mode: SearchMode = SearchMode.HYBRID,
    k: int = 10,
    exclude: str | None = None,
    query_vector: Sequence[float] | None = None,
    ttl_s: int = 300,
) -> list[SearchHit]:
    """`search`, with results kept in Redis for a few minutes (see app/cache.py).

    The key includes the search generation, which goes up whenever a newly resolved ticket
    becomes searchable, so a cached result never hides a fix that was just added.
    """
    if cache is None:
        return await search(
            collection,
            embedder,
            text=text,
            mode=mode,
            k=k,
            exclude=exclude,
            query_vector=query_vector,
        )
    generation = await cache.search_generation()
    parts = [generation, embedder.model_id, mode.value, k, exclude, text]
    if generation >= 0 and (stored := await cache.get("search", parts)) is not None:
        return [SearchHit(**hit) for hit in stored]
    hits = await search(
        collection, embedder, text=text, mode=mode, k=k, exclude=exclude, query_vector=query_vector
    )
    if generation >= 0:
        await cache.set("search", parts, [h.model_dump(mode="json") for h in hits], ttl_s)
    return hits
