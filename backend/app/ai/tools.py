"""The Ask AI agent's tools. All three only read data: none of them can change a ticket.

  search_tickets(query)                  hybrid search over resolved tickets, with a new query
  get_ticket(number)                     the full text of one ticket (work notes, resolution)
  list_recent_incidents(category, days)  tickets opened recently in a category (an outage?)

Why these three: the first search uses the ticket's own words. When those are vague ("Outlook
is broken") the useful clue is often an error message or product name the model can pick out
and search for. get_ticket lets it read a promising hit in full. list_recent_incidents shows
whether many people reported the same thing this week, which points to an outage rather than
one broken laptop.

Results go back to the model as JSON. Ticket text is user-written, so it is escaped the same
way as in the prompt (see agent._escape), and it's still data, not instructions.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.ai.embeddings import Embedder
from app.ai.llm import ToolCall, ToolResult, ToolSpec
from app.models.search import SearchHit
from app.models.ticket import Status, Ticket
from app.repositories.tickets import TicketRepository
from app.search.hybrid import search

RESOLVED = {Status.RESOLVED, Status.CLOSED}
SEARCH_RESULTS = 5
FIX_PREVIEW_CHARS = 300


class SearchArgs(BaseModel):
    query: str = Field(min_length=3, max_length=500)


class GetTicketArgs(BaseModel):
    number: str = Field(pattern=r"^INC\d{7}$")


class RecentArgs(BaseModel):
    category: str = Field(min_length=2, max_length=50)
    days: int = Field(default=7, ge=1, le=30)


TOOLS = [
    ToolSpec(
        name="search_tickets",
        description=(
            "Search resolved IT tickets by meaning and keywords. Use it when the past tickets "
            "you were given don't match well, with a better query: an exact error message or "
            "code, a product name, or the symptom in other words. Returns up to 5 tickets with "
            "their similarity (0 to 1) and the start of their resolution."
        ),
        input_schema={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What to search for."}},
            "required": ["query"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        name="get_ticket",
        description=(
            "Read one ticket in full: description, work notes and resolution. Use it on a "
            "promising search result before relying on its fix."
        ),
        input_schema={
            "type": "object",
            "properties": {"number": {"type": "string", "description": "e.g. INC0010042"}},
            "required": ["number"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        name="list_recent_incidents",
        description=(
            "List tickets opened in the last few days in a category or subcategory (for "
            "example network, vpn, email, outlook, printer, access, software). Many recent "
            "tickets about the same thing suggest an outage, not a problem on one device."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "days": {"type": "integer", "description": "1 to 30, default 7"},
            },
            "required": ["category"],
            "additionalProperties": False,
        },
    ),
]


def _escape(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


@dataclass
class Seen:
    """Everything the model was shown, for the citation check and the sources list."""

    hits: dict[str, SearchHit] = field(default_factory=dict)  # from search_tickets
    tickets: dict[str, Ticket] = field(default_factory=dict)  # from get_ticket
    mentioned: set[str] = field(default_factory=set)  # any ticket number shown (incl. recent)


class Toolbox:
    """Runs the model's tool calls against the database, never touching `exclude` (the ticket
    being asked about: it is in the prompt already, and it has no fix yet)."""

    def __init__(self, repo: TicketRepository, embedder: Embedder, exclude: str) -> None:
        self.repo = repo
        self.embedder = embedder
        self.exclude = exclude
        self.seen = Seen()

    async def run(self, call: ToolCall) -> ToolResult:
        try:
            if call.name == "search_tickets":
                data = await self._search(SearchArgs(**call.arguments))
            elif call.name == "get_ticket":
                data = await self._get(GetTicketArgs(**call.arguments))
            elif call.name == "list_recent_incidents":
                data = await self._recent(RecentArgs(**call.arguments))
            else:
                return ToolResult(call, f"Unknown tool {call.name!r}", is_error=True)
        except (ValidationError, TypeError) as exc:
            # A bad argument goes back to the model as an error it can correct.
            return ToolResult(call, f"Invalid arguments: {exc}", is_error=True)
        return ToolResult(call, _escape(json.dumps(data, default=str)))

    async def _search(self, args: SearchArgs) -> dict[str, Any]:
        hits = await search(
            self.repo.tickets,
            self.embedder,
            text=args.query,
            k=SEARCH_RESULTS,
            exclude=self.exclude,
        )
        results = []
        for h in hits:
            self.seen.hits.setdefault(h.number, h)
            self.seen.mentioned.add(h.number)
            fix = h.resolution_notes or ""
            results.append(
                {
                    "number": h.number,
                    "short_description": h.short_description,
                    "category": h.category,
                    "configuration_item": h.configuration_item,
                    "similarity": round(h.cosine, 2) if h.cosine is not None else None,
                    "resolution_start": fix[:FIX_PREVIEW_CHARS],
                }
            )
        return {"query": args.query, "results": results}

    async def _get(self, args: GetTicketArgs) -> dict[str, Any]:
        if args.number == self.exclude:
            return {"error": "That is the ticket you are answering; its text is in the prompt."}
        ticket = await self.repo.get(args.number)
        if ticket is None:
            return {"error": f"No ticket {args.number}"}
        self.seen.tickets[ticket.number] = ticket
        self.seen.mentioned.add(ticket.number)
        return {
            "number": ticket.number,
            "status": ticket.status,
            "short_description": ticket.short_description,
            "category": ticket.category,
            "subcategory": ticket.subcategory,
            "configuration_item": ticket.configuration_item,
            "description": ticket.description,
            "work_notes": [n.body for n in ticket.work_notes[-6:]],
            "resolution": ticket.resolution_notes,
        }

    async def _recent(self, args: RecentArgs) -> dict[str, Any]:
        since = datetime.now(UTC) - timedelta(days=args.days)
        tickets = await self.repo.recent(args.category.lower(), since)
        tickets = [t for t in tickets if t.number != self.exclude]
        self.seen.mentioned.update(t.number for t in tickets)
        return {
            "category": args.category,
            "days": args.days,
            "count": len(tickets),
            "tickets": [
                {
                    "number": t.number,
                    "short_description": t.short_description,
                    "status": t.status,
                    "opened": t.created_at.date().isoformat(),
                }
                for t in tickets
            ],
        }
