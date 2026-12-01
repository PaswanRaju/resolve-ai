"""All MongoDB access for tickets lives here, so routes never touch the database directly.

That keeps routes small and makes the storage easy to swap or test.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, DESCENDING, ReturnDocument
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
    WorkNoteCreate,
)

NUMBER_OFFSET = 10000  # first ticket is INC0010001, like a fresh ServiceNow instance

# What reads return: never MongoDB's internal _id, and never the hidden evaluation labels.
PUBLIC_FIELDS = {"_id": 0, "labels": 0}


class TicketRepository:
    def __init__(self, db: AsyncDatabase) -> None:
        self.tickets = db["tickets"]
        self.counters = db["counters"]

    async def ensure_indexes(self) -> None:
        await self.tickets.create_index("number", unique=True)
        await self.tickets.create_index([("status", ASCENDING), ("created_at", DESCENDING)])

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

    async def list(
        self,
        *,
        status: Status | None = None,
        priority: Priority | None = None,
        q: str | None = None,
        limit: int = 20,
        skip: int = 0,
    ) -> tuple[list[Ticket], int]:
        query: dict[str, Any] = {}
        if status:
            query["status"] = status
        if priority:
            query["priority"] = priority
        if q:
            # Plain text match for now. Semantic search (embeddings) comes in step 4.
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

    async def add_work_note(self, number: str, note: WorkNoteCreate) -> Ticket | None:
        work_note = WorkNote(**note.model_dump())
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

    async def resolve(self, number: str, req: ResolveRequest) -> Ticket | None:
        now = datetime.now(UTC)
        doc = await self.tickets.find_one_and_update(
            {"number": number},
            {
                "$set": {
                    "status": Status.RESOLVED,
                    "resolution_notes": req.resolution_notes,
                    "resolved_by": req.resolved_by,
                    "resolved_at": now,
                    "updated_at": now,
                }
            },
            projection=PUBLIC_FIELDS,
            return_document=ReturnDocument.AFTER,
        )
        return Ticket(**doc) if doc else None
