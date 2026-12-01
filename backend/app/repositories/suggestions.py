"""Storage for Ask AI answers (the ai_suggestions collection).

Every answer is kept with what produced it: the retrieved tickets and their scores, the model,
the prompt version, token counts, cost and timings. That record is what the feedback loop
(step 6), the evaluations (step 8) and a cost panel are built on.
"""

from pymongo import DESCENDING
from pymongo.asynchronous.database import AsyncDatabase

from app.ai.schemas import Suggestion


class SuggestionRepository:
    def __init__(self, db: AsyncDatabase) -> None:
        self.suggestions = db["ai_suggestions"]

    async def ensure_indexes(self) -> None:
        await self.suggestions.create_index("id", unique=True)
        await self.suggestions.create_index([("ticket_number", 1), ("created_at", DESCENDING)])

    async def add(self, suggestion: Suggestion) -> None:
        await self.suggestions.insert_one(suggestion.model_dump(mode="python"))

    async def for_ticket(self, number: str, limit: int = 10) -> list[Suggestion]:
        cursor = (
            self.suggestions.find({"ticket_number": number}, {"_id": 0})
            .sort("created_at", DESCENDING)
            .limit(limit)
        )
        return [Suggestion(**doc) async for doc in cursor]
