"""Rate limiter and daily budget. Needs only Redis."""

import time
from datetime import UTC, datetime

import pytest

from app.ratelimit import (
    BudgetExceeded,
    CostBreaker,
    Limit,
    RateLimited,
    RateLimiter,
    seconds_until_tomorrow,
)
from tests.redis_helpers import with_redis


def test_the_eleventh_request_in_a_minute_is_refused() -> None:
    async def go(r):
        limiter = RateLimiter(r)
        limits = [Limit(10, 60, "minute")]
        for _ in range(10):
            await limiter.hit("ask", "alice", limits)
        with pytest.raises(RateLimited) as refused:
            await limiter.hit("ask", "alice", limits)
        # Someone else has their own allowance.
        await limiter.hit("ask", "bob", limits)
        return refused.value

    refused = with_redis(go)
    assert 1 <= refused.retry_after_s <= 60


def test_the_window_slides() -> None:
    async def go(r):
        limiter = RateLimiter(r)
        limits = [Limit(2, 1, "second")]
        await limiter.hit("ask", "alice", limits)
        await limiter.hit("ask", "alice", limits)
        with pytest.raises(RateLimited):
            await limiter.hit("ask", "alice", limits)
        time.sleep(1.05)  # the first two leave the 1-second window
        await limiter.hit("ask", "alice", limits)

    with_redis(go)


def test_a_refused_request_uses_up_nothing() -> None:
    # The per-day window must not count requests the per-minute window refused.
    async def go(r):
        limiter = RateLimiter(r)
        limits = [Limit(1, 60, "minute"), Limit(5, 86400, "day")]
        await limiter.hit("ask", "alice", limits)
        for _ in range(3):
            with pytest.raises(RateLimited):
                await limiter.hit("ask", "alice", limits)
        return await r.zcard("ratelimit:ask:day:alice")

    assert with_redis(go) == 1


def test_budget_breaker_trips_once_spending_passes_the_budget() -> None:
    async def go(r):
        breaker = CostBreaker(r, daily_budget_usd=0.05)
        await breaker.check()
        assert await breaker.add(0.03) == pytest.approx(0.03)
        await breaker.check()  # 0.03 < 0.05: still fine
        await breaker.add(0.03)
        with pytest.raises(BudgetExceeded) as stopped:
            await breaker.check()
        ttl = await r.ttl(CostBreaker.key())
        return stopped.value, ttl

    stopped, ttl = with_redis(go)
    assert stopped.retry_after_s >= 1
    assert 0 < ttl <= 2 * 86400  # the counter cleans itself up


def test_seconds_until_tomorrow() -> None:
    assert seconds_until_tomorrow(datetime(2026, 12, 1, 23, 59, 0, tzinfo=UTC)) == 60
