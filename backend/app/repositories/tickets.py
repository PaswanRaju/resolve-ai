"""All MongoDB access for tickets lives here, so routes never touch the database directly.

That keeps routes small and makes the storage easy to swap or test.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING, ReturnDocument, UpdateOne
from pymongo.asynchronous.database import AsyncDatabase

from app.models.ticket import (
    LabeledTicket,
    Priority,
    ResolveRequest,
    Status,
    Ticket,
    TicketCreate,
    TicketUpdate,
    WorkNote,
)

NUMBER_OFFSET = 10000  # first ticket is INC0010001, like a fresh ServiceNow instance

# What reads return: never MongoDB's internal _id, the hidden evaluation labels, or the
# embedding (384 to 1,024 numbers that only the search code needs).
PUBLIC_FIELDS = {"_id": 0, "labels": 0, "embedding": 0, "embedding_model": 0, "embedded_at": 0}

# The fields an embedding is built from (see app.search.hybrid.problem_text).
PROBLEM_FIELDS = (
    "short_description",
    "description",
    "category",
    "subcategory",
    "configuration_item",
)


class TicketRepository:
    def __init__(self, db: AsyncDatabase) -> None:
        self.tickets = db["tickets"]
        self.counters = db["counters"]

    async def ensure_indexes(self) -> None:
        await self.tickets.create_index("number", unique=True)
        await self.tickets.create_index([("status", ASCENDING), ("created_at", DESCENDING)])
        # A requester's "my tickets" list.
        await self.tickets.create_index([("caller", ASCENDING), ("created_at", DESCENDING)])

    async def _reserve_numbers(self, count: int) -> list[str]:
        """Reserve `count` consecutive ticket numbers with one atomic $inc.

        $inc is atomic, so two requests at the same moment never get overlapping numbers,
        even while the seed loader reserves 500 at a time and users open tickets in the app.
        upsert=True creates the counter on the very first ticket.
        """
        counter = await self.counters.find_one_and_update(
            {"_id": "ticket_number"},
            {"$inc": {"seq": count}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        last = counter["seq"]
        return [f"INC{NUMBER_OFFSET + seq:07d}" for seq in range(last - count + 1, last + 1)]

    async def _next_number(self) -> str:
        return (await self._reserve_numbers(1))[0]

    async def create(self, data: TicketCreate) -> Ticket:
        ticket = Ticket(**data.model_dump(), number=await self._next_number())
        await self.tickets.insert_one(ticket.model_dump())
        return ticket

    async def bulk_insert(self, drafts: Sequence[Mapping[str, Any]]) -> list[str]:
        """Insert many ready-made tickets (for example seed data) and return their numbers.

        Each draft is a full ticket without a number: historical dates, work notes, resolution
        and optional hidden labels. Every draft is validated before anything is written.
        """
        if not drafts:
            return []
        # Validate with a placeholder number first, so a bad draft doesn't waste numbers.
        tickets = [LabeledTicket(**draft, number="INC0000000") for draft in drafts]
        numbers = await self._reserve_numbers(len(tickets))
        docs = [
            ticket.model_copy(update={"number": number}).model_dump()
            for ticket, number in zip(tickets, numbers, strict=True)
        ]
        await self.tickets.insert_many(docs)
        return numbers

    async def get(self, number: str) -> Ticket | None:
        doc = await self.tickets.find_one({"number": number}, PUBLIC_FIELDS)
        return Ticket(**doc) if doc else None

    async def get_many(self, numbers: Sequence[str]) -> list[Ticket]:
        """Several tickets in one query, returned in the order of `numbers`."""
        docs = {
            doc["number"]: Ticket(**doc)
            async for doc in self.tickets.find({"number": {"$in": list(numbers)}}, PUBLIC_FIELDS)
        }
        return [docs[n] for n in numbers if n in docs]

    async def recent(self, category: str, since: datetime, limit: int = 10) -> list[Ticket]:
        """Tickets opened since `since` whose category or subcategory matches, newest first."""
        query = {
            "created_at": {"$gte": since},
            "$or": [{"category": category}, {"subcategory": category}],
        }
        cursor = self.tickets.find(query, PUBLIC_FIELDS).sort("created_at", DESCENDING).limit(limit)
        return [Ticket(**doc) async for doc in cursor]

    async def get_problem(self, number: str) -> dict[str, Any] | None:
        """The problem fields of a ticket, plus its stored embedding and model if it has one."""
        fields = {"_id": 0, "number": 1, "embedding": 1, "embedding_model": 1}
        fields.update(dict.fromkeys(PROBLEM_FIELDS, 1))
        return await self.tickets.find_one({"number": number}, fields)

    async def set_embedding(self, number: str, vector: list[float], model_id: str) -> None:
        await self.set_embeddings([(number, vector)], model_id)

    async def set_embeddings(
        self, vectors: Sequence[tuple[str, list[float]]], model_id: str
    ) -> None:
        """Store many embeddings in one round trip to MongoDB (bulk_write)."""
        now = datetime.now(UTC)
        await self.tickets.bulk_write(
            [
                UpdateOne(
                    {"number": number},
                    {"$set": {"embedding": v, "embedding_model": model_id, "embedded_at": now}},
                )
                for number, v in vectors
            ],
            ordered=False,
        )

    def needing_embedding(self, model_id: str, everything: bool = False):
        """Tickets with no embedding from `model_id` (or all tickets), as problem fields only."""
        query = {} if everything else {"embedding_model": {"$ne": model_id}}
        fields = {"_id": 0, "number": 1, **dict.fromkeys(PROBLEM_FIELDS, 1)}
        return self.tickets.find(query, fields)

    async def list(
        self,
        *,
        status: Status | None = None,
        priority: Priority | None = None,
        q: str | None = None,
        caller: str | None = None,
        limit: int = 20,
        skip: int = 0,
    ) -> tuple[list[Ticket], int]:
        query: dict[str, Any] = {}
        if caller:
            query["caller"] = caller
        if status:
            query["status"] = status
        if priority:
            query["priority"] = priority
        if q:
            # Simple substring filter for the list page. Ranked search by meaning is POST /search.
            pattern = {"$regex": re.escape(q), "$options": "i"}
            query["$or"] = [{"short_description": pattern}, {"description": pattern}]

        total = await self.tickets.count_documents(query)
        cursor = (
            self.tickets.find(query, PUBLIC_FIELDS)
            .sort("created_at", DESCENDING)
            .skip(skip)
            .limit(limit)
        )
        return [Ticket(**doc) async for doc in cursor], total

    async def update(self, number: str, changes: TicketUpdate) -> Ticket | None:
        fields = changes.model_dump(exclude_unset=True)
        fields["updated_at"] = datetime.now(UTC)
        doc = await self.tickets.find_one_and_update(
            {"number": number},
            {"$set": fields},
            projection=PUBLIC_FIELDS,
            return_document=ReturnDocument.AFTER,
        )
        return Ticket(**doc) if doc else None

    async def add_work_note(self, number: str, work_note: WorkNote) -> Ticket | None:
        doc = await self.tickets.find_one_and_update(
            {"number": number},
            {
                "$push": {"work_notes": work_note.model_dump()},
                "$set": {"updated_at": work_note.created_at},
            },
            projection=PUBLIC_FIELDS,
            return_document=ReturnDocument.AFTER,
        )
        return Ticket(**doc) if doc else None

    async def resolve(self, number: str, req: ResolveRequest, resolved_by: str) -> Ticket | None:
        now = datetime.now(UTC)
        doc = await self.tickets.find_one_and_update(
            {"number": number},
            {
                "$set": {
                    "status": Status.RESOLVED,
                    "resolution_notes": req.resolution_notes,
                    "resolved_by": resolved_by,
                    "resolved_at": now,
                    "updated_at": now,
                }
            },
            projection=PUBLIC_FIELDS,
            return_document=ReturnDocument.AFTER,
        )
        return Ticket(**doc) if doc else None
