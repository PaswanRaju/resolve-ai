"""Admin stats: is the AI helping, what does it cost, and is the plumbing healthy?

GET /admin/stats   admins only
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from app.auth.dependencies import Admin
from app.cache import Cache
from app.config import get_settings
from app.dependencies import get_cache, get_cost_breaker, get_suggestion_repo
from app.ratelimit import CostBreaker
from app.repositories.suggestions import SuggestionRepository
from app.worker.queue import DEAD_LETTER, GROUP, STREAM

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])

Suggestions = Annotated[SuggestionRepository, Depends(get_suggestion_repo)]
Breaker = Annotated[CostBreaker, Depends(get_cost_breaker)]
StatsCache = Annotated[Cache, Depends(get_cache)]


async def _jobs(request: Request) -> dict[str, Any]:
    redis = request.app.state.connections.redis
    try:
        pending = (await redis.xpending(STREAM, GROUP))["pending"]
    except Exception:  # no consumer group yet: the worker has never started
        pending = None
    dead = await redis.xrevrange(DEAD_LETTER, count=5)
    return {
        "queued_total": await redis.xlen(STREAM),
        "pending": pending,
        "dead_letters": await redis.xlen(DEAD_LETTER),
        "recent_dead_letters": [
            {k.decode(): v.decode() for k, v in fields.items() if k != b"payload"}
            for _, fields in dead
        ],
    }


@router.get("/stats")
async def stats(
    user: Admin,
    request: Request,
    suggestions: Suggestions,
    breaker: Breaker,
    cache: StatsCache,
) -> dict[str, Any]:
    totals = await suggestions.feedback_totals()
    rated = totals["up"] + totals["down"]
    result: dict[str, Any] = {
        "feedback": totals | {"helpful_rate": round(totals["up"] / rated, 3) if rated else None},
        "most_cited": await suggestions.most_cited(),
        "per_day": await suggestions.per_day(),
    }
    try:
        result["budget"] = {
            "spent_today_usd": round(await breaker.spent_today(), 4),
            "daily_budget_usd": get_settings().daily_ai_budget_usd,
        }
        result["cache"] = await cache.stats()
        result["jobs"] = await _jobs(request)
    except Exception as exc:
        logger.warning("Redis stats unavailable: %s", exc)
        result["redis_error"] = "Redis unavailable"
    return result
