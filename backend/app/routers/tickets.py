"""Ticket API.

POST   /tickets                       open a ticket                       anyone logged in
GET    /tickets                       list, with filters and paging       requesters: own only
GET    /tickets/{number}              one ticket                          requesters: own only
PATCH  /tickets/{number}              change fields (priority, status...) engineer, admin
POST   /tickets/{number}/work-notes   add a work note                     engineer, admin
POST   /tickets/{number}/resolve      resolve with resolution notes       engineer, admin

A requester asking for someone else's ticket gets 404, not 403: a 403 would confirm that the
ticket number exists.

Similar-ticket search lives in routers/search.py.
"""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, status

from app.auth.dependencies import AuthUser, CurrentUser, Staff
from app.dependencies import get_jobs, get_ticket_repo
from app.models.ticket import (
    Priority,
    ResolveRequest,
    Status,
    Ticket,
    TicketCreate,
    TicketList,
    TicketUpdate,
    WorkNote,
    WorkNoteCreate,
)
from app.repositories.tickets import TicketRepository
from app.worker.jobs import JobRunner

router = APIRouter(prefix="/tickets", tags=["tickets"])

Repo = Annotated[TicketRepository, Depends(get_ticket_repo)]
Jobs = Annotated[JobRunner, Depends(get_jobs)]
TicketNumber = Annotated[str, Path(pattern=r"^INC\d{7}$", examples=["INC0010001"])]


def can_see(user: AuthUser, ticket: Ticket) -> bool:
    return user.is_staff or ticket.caller == user.username


async def _get_open_ticket(repo: TicketRepository, number: str) -> Ticket:
    """Load a ticket that can still be changed. Closed tickets are read-only."""
    ticket = await repo.get(number)
    if ticket is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ticket {number} not found")
    if ticket.status == Status.CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Ticket {number} is closed")
    return ticket


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_ticket(
    data: TicketCreate, user: CurrentUser, repo: Repo, jobs: Jobs, background: BackgroundTasks
) -> Ticket:
    if not user.is_staff:
        # Requesters open tickets for themselves. Engineers may log one for someone else.
        data = data.model_copy(update={"caller": user.username})
    ticket = await repo.create(data)
    # Embedded by the worker, so opening a ticket stays fast. Open tickets get a vector too,
    # so they can look up similar past tickets straight away.
    await jobs.submit(background, "embed_ticket", number=ticket.number)
    return ticket


@router.get("")
async def list_tickets(
    repo: Repo,
    user: CurrentUser,
    status_: Annotated[Status | None, Query(alias="status")] = None,
    priority: Priority | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    skip: Annotated[int, Query(ge=0)] = 0,
) -> TicketList:
    items, total = await repo.list(
        status=status_,
        priority=priority,
        q=q,
        caller=None if user.is_staff else user.username,
        limit=limit,
        skip=skip,
    )
    return TicketList(items=items, total=total, limit=limit, skip=skip)


@router.get("/{number}")
async def get_ticket(number: TicketNumber, repo: Repo, user: CurrentUser) -> Ticket:
    ticket = await repo.get(number)
    if ticket is None or not can_see(user, ticket):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Ticket {number} not found")
    return ticket


@router.patch("/{number}")
async def update_ticket(
    number: TicketNumber,
    changes: TicketUpdate,
    user: Staff,
    repo: Repo,
    jobs: Jobs,
    background: BackgroundTasks,
) -> Ticket:
    ticket = await _get_open_ticket(repo, number)
    if changes.status == Status.RESOLVED and ticket.status != Status.RESOLVED:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Use POST /tickets/{number}/resolve to resolve a ticket",
        )
    updated = await repo.update(number, changes)
    assert updated is not None
    # The vector describes the problem, so only problem text changes need a new one.
    problem_changed = changes.model_fields_set & {"short_description", "description", "category"}
    if problem_changed:
        searchable = updated.status in (Status.RESOLVED, Status.CLOSED)
        await jobs.submit(background, "embed_ticket", number=number, bump_search=searchable)
    return updated


@router.post("/{number}/work-notes", status_code=status.HTTP_201_CREATED)
async def add_work_note(
    number: TicketNumber, note: WorkNoteCreate, user: Staff, repo: Repo
) -> Ticket:
    await _get_open_ticket(repo, number)
    updated = await repo.add_work_note(number, WorkNote(author=user.username, body=note.body))
    assert updated is not None
    return updated


@router.post("/{number}/resolve")
async def resolve_ticket(
    number: TicketNumber,
    req: ResolveRequest,
    user: Staff,
    repo: Repo,
    jobs: Jobs,
    background: BackgroundTasks,
) -> Ticket:
    ticket = await _get_open_ticket(repo, number)
    if ticket.status == Status.RESOLVED:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Ticket {number} is already resolved")
    updated = await repo.resolve(number, req, resolved_by=user.username)
    assert updated is not None
    # The worker makes sure it has a vector and drops cached searches, so this fix shows up
    # in the very next similar-ticket search.
    await jobs.submit(background, "embed_ticket", number=number, bump_search=True)
    return updated
