"""Storage for Ask AI answers (the ai_suggestions collection).

Every answer is kept with what produced it: the retrieved tickets and their scores, the model,
the prompt version, token counts, cost and timings, and later the engineer's feedback. That
record is what the feedback loop, the admin stats (step 6) and the evaluations (step 8) use.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import DESCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from app.ai.schemas import Feedback, Rating, Suggestion


class SuggestionRepository:
    def __init__(self, db: AsyncDatabase) -> None:
        self.suggestions = db["ai_suggestions"]

    async def ensure_indexes(self) -> None:
        await self.suggestions.create_index("id", unique=True)
        await self.suggestions.create_index([("ticket_number", 1), ("created_at", DESCENDING)])
        await self.suggestions.create_index([("created_at", DESCENDING)])

    async def add(self, suggestion: Suggestion) -> None:
        await self.suggestions.insert_one(suggestion.model_dump(mode="python"))

    async def get(self, suggestion_id: str) -> Suggestion | None:
        doc = await self.suggestions.find_one({"id": suggestion_id}, {"_id": 0})
        return Suggestion(**doc) if doc else None

    async def for_ticket(self, number: str, limit: int = 10) -> list[Suggestion]:
        cursor = (
            self.suggestions.find({"ticket_number": number}, {"_id": 0})
            .sort("created_at", DESCENDING)
            .limit(limit)
        )
        return [Suggestion(**doc) async for doc in cursor]

    async def set_feedback(self, suggestion_id: str, feedback: Feedback) -> Suggestion | None:
        doc = await self.suggestions.find_one_and_update(
            {"id": suggestion_id},
            {"$set": {"feedback": feedback.model_dump(mode="python")}},
            projection={"_id": 0},
            return_document=ReturnDocument.AFTER,
        )
        return Suggestion(**doc) if doc else None

    # ------------------------------------------------------------------ admin stats

    async def feedback_totals(self) -> dict[str, int]:
        pipeline: list[dict[str, Any]] = [
            {
                "$group": {
                    "_id": None,
                    "answers": {"$sum": 1},
                    "with_feedback": {"$sum": {"$cond": [{"$ifNull": ["$feedback", False]}, 1, 0]}},
                    "up": {"$sum": {"$cond": [{"$eq": ["$feedback.rating", Rating.UP]}, 1, 0]}},
                    "down": {"$sum": {"$cond": [{"$eq": ["$feedback.rating", Rating.DOWN]}, 1, 0]}},
                    "fixed_it": {"$sum": {"$cond": [{"$eq": ["$feedback.fixed_it", True]}, 1, 0]}},
                }
            },
            {"$project": {"_id": 0}},
        ]
        rows = await (await self.suggestions.aggregate(pipeline)).to_list()
        empty = {"answers": 0, "with_feedback": 0, "up": 0, "down": 0, "fixed_it": 0}
        return rows[0] if rows else empty

    async def most_cited(self, limit: int = 10) -> list[dict[str, Any]]:
        """Past tickets whose fixes the AI cited most, with how often those answers got a 👍."""
        pipeline: list[dict[str, Any]] = [
            {"$unwind": "$sources"},
            {"$match": {"sources.cited": True}},
            {
                "$group": {
                    "_id": "$sources.number",
                    "short_description": {"$first": "$sources.short_description"},
                    "cited": {"$sum": 1},
                    "up": {"$sum": {"$cond": [{"$eq": ["$feedback.rating", Rating.UP]}, 1, 0]}},
                    "down": {"$sum": {"$cond": [{"$eq": ["$feedback.rating", Rating.DOWN]}, 1, 0]}},
                }
            },
            {"$sort": {"cited": -1, "_id": 1}},
            {"$limit": limit},
            {
                "$project": {
                    "_id": 0,
                    "number": "$_id",
                    "short_description": 1,
                    "cited": 1,
                    "up": 1,
                    "down": 1,
                }
            },
        ]
        return await (await self.suggestions.aggregate(pipeline)).to_list()

    async def per_day(self, days: int = 14) -> list[dict[str, Any]]:
        """Answers, estimated cost, tokens and average latency per day (UTC), oldest first."""
        since = datetime.now(UTC) - timedelta(days=days)
        pipeline: list[dict[str, Any]] = [
            {"$match": {"created_at": {"$gte": since}}},
            {
                "$group": {
                    "_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}},
                    "answers": {"$sum": 1},
                    "cost_usd": {"$sum": "$usage.cost_usd"},
                    "input_tokens": {"$sum": "$usage.input_tokens"},
                    "output_tokens": {"$sum": "$usage.output_tokens"},
                    "avg_total_ms": {"$avg": "$timings.total_ms"},
                }
            },
            {"$sort": {"_id": 1}},
            {
                "$project": {
                    "_id": 0,
                    "day": "$_id",
                    "answers": 1,
                    "cost_usd": 1,
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "avg_total_ms": {"$round": ["$avg_total_ms", 0]},
                }
            },
        ]
        return await (await self.suggestions.aggregate(pipeline)).to_list()
