"""Redis caches: embeddings, similar-ticket searches and Ask AI answers.

Every cache key is a hash of *everything that affects the result*, so a stale entry is never a
wrong entry, just an unused one that expires:

  embedding  hash(model, text)                                         30 days
  search     hash(search generation, mode, k, text, excluded ticket)    5 minutes
  answer     hash(model, prompt version, mode, ticket number,
                  ticket text, retrieved ticket numbers)                24 hours

The *search generation* is a counter the worker bumps whenever a ticket becomes searchable
(resolved and embedded). It is part of the search key, so the moment a new fix is searchable,
every cached search misses and runs again. The answer key includes the retrieved tickets for
the same reason: when a newly resolved ticket enters the top 5, the old answer isn't reused.

Deliberately *not* done: semantic caching (reusing an answer for a "similar enough" ticket).
Two similar-looking tickets often have different causes, and a wrong cache hit means a wrong fix.

The cache never breaks a request: if Redis is down, every lookup is a miss and writes are
skipped, so the app is slower, not broken.
"""

import hashlib
import json
import logging
from collections.abc import Sequence
from typing import Any

from redis.asyncio import Redis

from app.ai.embeddings import Embedder

logger = logging.getLogger(__name__)

STATS_KEY = "stats:cache"  # a hash: {"answer:hit": 12, "answer:miss": 30, ...}
GENERATION_KEY = "search:generation"


def cache_key(name: str, parts: Sequence[Any]) -> str:
    raw = json.dumps(list(parts), sort_keys=True, default=str, separators=(",", ":"))
    return f"cache:{name}:{hashlib.sha256(raw.encode()).hexdigest()}"


class Cache:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def _count(self, name: str, outcome: str, n: int = 1) -> None:
        try:
            await self.redis.hincrby(STATS_KEY, f"{name}:{outcome}", n)
        except Exception:
            pass

    async def get(self, name: str, parts: Sequence[Any]) -> Any | None:
        try:
            raw = await self.redis.get(cache_key(name, parts))
        except Exception as exc:
            logger.warning("Cache read failed (%s), treating as a miss: %s", name, exc)
            return None
        await self._count(name, "hit" if raw is not None else "miss")
        return json.loads(raw) if raw is not None else None

    async def set(self, name: str, parts: Sequence[Any], value: Any, ttl_s: int) -> None:
        try:
            await self.redis.set(cache_key(name, parts), json.dumps(value, default=str), ex=ttl_s)
        except Exception as exc:
            logger.warning("Cache write failed (%s): %s", name, exc)

    async def search_generation(self) -> int:
        try:
            return int(await self.redis.get(GENERATION_KEY) or 0)
        except Exception:
            return -1  # Redis is down; the search cache is skipped anyway

    async def bump_search_generation(self) -> None:
        await self.redis.incr(GENERATION_KEY)

    async def stats(self) -> dict[str, int]:
        raw = await self.redis.hgetall(STATS_KEY)
        return {k.decode(): int(v) for k, v in raw.items()}


class CachedEmbedder:
    """Wraps any Embedder: texts embedded before come from Redis, the rest from the model.

    Embedding is the slow part of a search with the local model, and costs money on Bedrock.
    The same text with the same model always gives the same vector, so it never has to be
    computed twice.
    """

    def __init__(self, inner: Embedder, redis: Redis, ttl_s: int) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.dimensions = inner.dimensions
        self._redis = redis
        self._ttl = ttl_s
        self._cache = Cache(redis)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        keys = [cache_key("embedding", [self.model_id, t]) for t in texts]
        try:
            stored = await self._redis.mget(keys)
        except Exception as exc:
            logger.warning("Embedding cache unavailable: %s", exc)
            return await self.inner.embed(texts)

        vectors: list[list[float] | None] = [json.loads(s) if s else None for s in stored]
        missing = [i for i, v in enumerate(vectors) if v is None]
        await self._cache._count("embedding", "hit", len(texts) - len(missing))
        await self._cache._count("embedding", "miss", len(missing))
        if missing:
            fresh = await self.inner.embed([texts[i] for i in missing])
            try:
                async with self._redis.pipeline(transaction=False) as pipe:
                    for i, vector in zip(missing, fresh, strict=True):
                        pipe.set(keys[i], json.dumps(vector), ex=self._ttl)
                    await pipe.execute()
            except Exception as exc:
                logger.warning("Embedding cache write failed: %s", exc)
            for i, vector in zip(missing, fresh, strict=True):
                vectors[i] = vector
        return vectors  # type: ignore[return-value]
