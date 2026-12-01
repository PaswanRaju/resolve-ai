"""Run a coroutine against a fresh, empty Redis test database (no MongoDB needed)."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from redis.asyncio import Redis

from app.config import get_settings

T = TypeVar("T")


def with_redis[T](test: Callable[[Redis], Awaitable[T]]) -> T:
    async def go() -> T:
        r = Redis.from_url(get_settings().redis_url)
        await r.flushdb()
        try:
            return await test(r)
        finally:
            await r.flushdb()
            await r.aclose()

    return asyncio.run(go())
