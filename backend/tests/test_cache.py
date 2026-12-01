"""Redis caches. Need only Redis."""

from app.cache import Cache, CachedEmbedder, cache_key
from tests.redis_helpers import with_redis


class CountingEmbedder:
    model_id = "counting"
    dimensions = 2

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def embed(self, texts):
        self.texts += list(texts)
        return [[float(len(t)), 1.0] for t in texts]


def test_cache_key_changes_with_any_part() -> None:
    base = cache_key("answer", ["model", "ask_v1", ["INC1", "INC2"]])
    assert base == cache_key("answer", ["model", "ask_v1", ["INC1", "INC2"]])
    assert base != cache_key("answer", ["model", "ask_v2", ["INC1", "INC2"]])
    assert base != cache_key("answer", ["model", "ask_v1", ["INC2", "INC1"]])
    assert base != cache_key("search", ["model", "ask_v1", ["INC1", "INC2"]])


def test_embeddings_are_computed_once() -> None:
    async def go(r):
        inner = CountingEmbedder()
        embedder = CachedEmbedder(inner, r, ttl_s=60)
        first = await embedder.embed(["vpn drops", "printer jam"])
        second = await embedder.embed(["printer jam", "new text", "vpn drops"])
        return inner.texts, first, second, await Cache(r).stats()

    model_saw, first, second, stats = with_redis(go)
    assert model_saw == ["vpn drops", "printer jam", "new text"]  # nothing embedded twice
    assert second == [first[1], [8.0, 1.0], first[0]]  # results stay in order
    assert stats == {"embedding:hit": 2, "embedding:miss": 3}


def test_get_set_and_search_generation() -> None:
    async def go(r):
        cache = Cache(r)
        assert await cache.get("answer", ["a"]) is None
        await cache.set("answer", ["a"], "suggestion-id", ttl_s=60)
        hit = await cache.get("answer", ["a"])
        assert await cache.search_generation() == 0
        await cache.bump_search_generation()
        return hit, await cache.search_generation(), await r.ttl(cache_key("answer", ["a"]))

    hit, generation, ttl = with_redis(go)
    assert hit == "suggestion-id" and generation == 1 and 0 < ttl <= 60


def test_a_redis_outage_is_a_cache_miss_not_an_error() -> None:
    import asyncio

    from redis.asyncio import Redis

    async def go():
        down = Redis.from_url("redis://localhost:1/0", socket_connect_timeout=0.2)
        inner = CountingEmbedder()
        vectors = await CachedEmbedder(inner, down, ttl_s=60).embed(["x"])
        cache = Cache(down)
        miss = await cache.get("answer", ["a"])
        await cache.set("answer", ["a"], "id", ttl_s=60)  # silently skipped
        await down.aclose()
        return vectors, miss, await cache.search_generation()

    vectors, miss, generation = asyncio.run(go())
    assert vectors == [[1.0, 1.0]] and miss is None and generation == -1
