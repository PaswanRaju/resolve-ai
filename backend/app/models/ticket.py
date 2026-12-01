"""Ticket data models, loosely based on a ServiceNow incident."""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Priority(StrEnum):
    CRITICAL = "1-critical"
    HIGH = "2-high"
    MODERATE = "3-moderate"
    LOW = "4-low"


class Status(StrEnum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    ON_HOLD = "on_hold"
    RESOLVED = "resolved"
    CLOSED = "closed"


def _now() -> datetime:
    return datetime.now(UTC)


class WorkNoteCreate(BaseModel):
    """What an engineer sends to add a work note. The author is the logged-in user."""

    body: str = Field(min_length=1)


class WorkNote(WorkNoteCreate):
    """A note an engineer adds while working the ticket. These feed the RAG index later."""

    author: str = Field(min_length=1)
    created_at: datetime = Field(default_factory=_now)


class TicketCreate(BaseModel):
    """What a user sends to open a ticket."""

    short_description: str = Field(min_length=5, max_length=160)
    description: str = Field(min_length=1)
    category: str = "general"
    priority: Priority = Priority.MODERATE
    caller: str = Field(min_length=1)
    subcategory: str | None = None
    configuration_item: str | None = Field(default=None, examples=["GlobalProtect 6.2"])


class TicketUpdate(BaseModel):
    """Fields an engineer can change. Every field is optional: only sent fields change.

    Resolving goes through its own endpoint, because it needs resolution notes.
    """

    short_description: str | None = Field(default=None, min_length=5, max_length=160)
    description: str | None = Field(default=None, min_length=1)
    category: str | None = None
    priority: Priority | None = None
    status: Status | None = None
    assignment_group: str | None = None


class ResolveRequest(BaseModel):
    """Resolution notes. The engineer who resolves is the logged-in user."""

    resolution_notes: str = Field(min_length=10)


class Ticket(TicketCreate):
    """A stored ticket."""

    number: str = Field(pattern=r"^INC\d{7}$", examples=["INC0010001"])
    source: str = (
        "portal"  # "portal" (opened in the app), "synthetic" (seed data), later "servicenow"
    )
    status: Status = Status.NEW
    assignment_group: str | None = None
    work_notes: list[WorkNote] = Field(default_factory=list)
    resolution_notes: str | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)


class TicketLabels(BaseModel):
    """Hidden ground truth on synthetic tickets: which known problem the ticket really is.

    Stored in MongoDB so evaluations can check search results, but never returned by the API:
    the repository leaves it out of every read, and `Ticket` has no such field.
    """

    archetype_id: str
    root_cause_id: str
    vague: bool = False  # description deliberately too vague to diagnose
    duplicate_group: str | None = None  # tickets reporting the same incident share this id


class LabeledTicket(Ticket):
    """A ticket plus its hidden labels. Only the seed loader and evaluations use this."""

    labels: TicketLabels | None = None


class TicketList(BaseModel):
    items: list[Ticket]
    total: int
    limit: int
    skip: int
