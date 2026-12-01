"""Rate limits and the daily AI budget, both kept in Redis.

Rate limit: a *sliding window* per user. Each request is one entry in a Redis sorted set, scored
by its time in milliseconds. To check, drop entries older than the window and count the rest.
Unlike a fixed window (a counter reset every minute), a burst at 0:59 and another at 1:01 can't
add up to twice the limit.

The check and the add run as one Lua script. Redis runs a script without interleaving other
commands, so two requests arriving together can't both see "9 used" and both get in.

Daily budget ("circuit breaker"): after every model call, its estimated cost is added to a
counter for today (UTC). Once the counter passes DAILY_AI_BUDGET_USD, Ask AI stops calling the
model until tomorrow. Even if someone hammers the public demo, the AWS bill can't run away.
"""

import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis

# KEYS: one sorted set per window. ARGV: now_ms, a unique member, then (window_ms, limit) pairs.
# Either every window has room and the request is added to all of them, or none is touched and
# the script returns how long until the fullest window frees a slot.
_SLIDING_WINDOW = """
local now = tonumber(ARGV[1])
local wait = 0
for i, key in ipairs(KEYS) do
  local window = tonumber(ARGV[1 + 2 * i])
  local limit = tonumber(ARGV[2 + 2 * i])
  redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
  if redis.call('ZCARD', key) >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    wait = math.max(wait, tonumber(oldest[2]) + window - now)
  end
end
if wait > 0 then
  return wait
end
for i, key in ipairs(KEYS) do
  redis.call('ZADD', key, now, ARGV[2])
  redis.call('PEXPIRE', key, tonumber(ARGV[1 + 2 * i]))
end
return 0
"""


@dataclass(frozen=True)
class Limit:
    count: int
    seconds: int
    name: str  # part of the Redis key, for example "minute"


class RateLimited(Exception):
    def __init__(self, retry_after_s: int, message: str) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._script = redis.register_script(_SLIDING_WINDOW)

    async def hit(self, scope: str, who: str, limits: list[Limit]) -> None:
        """Count one request for `who`, or raise RateLimited if any limit is used up."""
        keys = [f"ratelimit:{scope}:{limit.name}:{who}" for limit in limits]
        args: list[int | str] = [int(time.time() * 1000), uuid.uuid4().hex]
        for limit in limits:
            args += [limit.seconds * 1000, limit.count]
        wait_ms = int(await self._script(keys=keys, args=args))
        if wait_ms > 0:
            raise RateLimited(
                max(1, -(-wait_ms // 1000)),  # round up to whole seconds
                "Too many requests, please wait a moment",
            )


def _today(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m-%d")


def seconds_until_tomorrow(now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


class BudgetExceeded(RateLimited):
    pass


class CostBreaker:
    """Today's estimated AI spend, in Redis, shared by every backend container."""

    def __init__(self, redis: Redis, daily_budget_usd: float) -> None:
        self._redis = redis
        self.budget = daily_budget_usd

    @staticmethod
    def key(day: str | None = None) -> str:
        return f"ai_cost:{day or _today()}"

    async def spent_today(self) -> float:
        return float(await self._redis.get(self.key()) or 0)

    async def check(self) -> None:
        if await self.spent_today() >= self.budget:
            raise BudgetExceeded(
                seconds_until_tomorrow(),
                "Today's AI budget is used up. Ask AI is back tomorrow (UTC).",
            )

    async def add(self, cost_usd: float) -> float:
        """Add a model call's cost to today's total. The key expires after two days."""
        key = self.key()
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incrbyfloat(key, cost_usd)
            pipe.expire(key, 2 * 24 * 3600)
            total, _ = await pipe.execute()
        return float(total)
