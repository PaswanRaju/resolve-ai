"""Ask AI, version 1: a fixed retrieval-augmented generation (RAG) pipeline.

    ticket ─▶ hybrid search (top 5 resolved tickets) ─▶ prompt ─▶ one model call
           ─▶ JSON answer ─▶ citation check ─▶ stored in ai_suggestions ─▶ API

Why a fixed pipeline first: it's predictable, cheap (one model call), easy to test and easy to
explain. A small agent loop, where the model can search again with a better query, comes next
and will be measured against this pipeline in step 8.

The pieces that don't touch the database (`build_prompt`, `suggest`) are separate from the one
that does (`ask_ai`), so they can be unit tested without MongoDB.
"""

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from app.ai.citations import check_citations
from app.ai.embeddings import Embedder
from app.ai.llm import LLM, LLMError, LLMReply
from app.ai.schemas import (
    ANSWER_SCHEMA,
    AIAnswer,
    Source,
    Suggestion,
    Timings,
    Usage,
)
from app.config import Settings
from app.models.search import SearchHit
from app.models.ticket import Ticket
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.search.hybrid import problem_text, search

PROMPT_VERSION = "ask_v1"
SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text()

# Keep the prompt small and predictable: the latest few work notes of each past ticket,
# each cut to a sensible length. The resolution notes are always included in full.
MAX_NOTES_PER_TICKET = 6
MAX_NOTE_CHARS = 1200


class TicketNotFound(Exception):
    pass


@dataclass
class Retrieved:
    """A past ticket found by search, with its full text for the prompt."""

    hit: SearchHit
    ticket: Ticket


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + " [...]"


def _escape(text: str) -> str:
    """Stop ticket text from closing our tags early (a simple prompt-injection trick)."""
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _ticket_block(ticket: Ticket, include_fix: bool) -> str:
    lines = [
        f"Short description: {ticket.short_description}",
        f"Category: {ticket.category}" + (f" / {ticket.subcategory}" if ticket.subcategory else ""),
    ]
    if ticket.configuration_item:
        lines.append(f"Configuration item: {ticket.configuration_item}")
    lines.append(f"Description: {ticket.description}")
    notes = ticket.work_notes[-MAX_NOTES_PER_TICKET:]
    if notes:
        lines.append("Work notes:")
        lines += [f"- {_clip(n.body, MAX_NOTE_CHARS)}" for n in notes]
    if include_fix and ticket.resolution_notes:
        lines.append(f"Resolution: {ticket.resolution_notes}")
    return _escape("\n".join(lines))


def build_prompt(ticket: Ticket, retrieved: list[Retrieved], weak_match: bool) -> str:
    """The user message: the new ticket, then the past tickets, each inside its own tags."""
    parts = [f"<new_ticket>\n{_ticket_block(ticket, include_fix=False)}\n</new_ticket>"]
    for r in retrieved:
        similarity = f' similarity="{r.hit.cosine:.2f}"' if r.hit.cosine is not None else ""
        parts.append(
            f'<past_ticket number="{r.ticket.number}"{similarity}>\n'
            f"{_ticket_block(r.ticket, include_fix=True)}\n</past_ticket>"
        )
    if not retrieved:
        parts.append("No past tickets were found.")
    elif weak_match:
        parts.append(
            "Note: even the closest past ticket is only a weak match. Unless one of them is "
            "clearly the same problem, treat this as no good match."
        )
    parts.append(
        "Suggest how to fix the new ticket, following your instructions. "
        "Cite only the past ticket numbers shown above."
    )
    return "\n\n".join(parts)


def estimate_cost(reply: LLMReply, settings: Settings) -> float:
    if reply.model.startswith(("fake", "ollama/")):
        return 0.0  # local models cost nothing per call
    return round(
        reply.input_tokens / 1e6 * settings.llm_input_usd_per_mtok
        + reply.output_tokens / 1e6 * settings.llm_output_usd_per_mtok,
        6,
    )


async def suggest(
    llm: LLM,
    ticket: Ticket,
    retrieved: list[Retrieved],
    settings: Settings,
    search_ms: int = 0,
) -> Suggestion:
    """Ask the model, check the answer, and package it as a Suggestion (not stored yet)."""
    cosines = [r.hit.cosine for r in retrieved if r.hit.cosine is not None]
    best = max(cosines) if cosines else None
    weak = best is None or best < settings.ask_min_similarity

    prompt = build_prompt(ticket, retrieved, weak)
    started = time.perf_counter()
    reply = await llm.complete_json(prompt, system=SYSTEM_PROMPT, schema=ANSWER_SCHEMA)
    llm_ms = round((time.perf_counter() - started) * 1000)

    try:
        answer = AIAnswer.model_validate(json.loads(reply.text))
    except (json.JSONDecodeError, ValidationError) as exc:
        # Can't happen with Claude's structured outputs; can with a small local model.
        raise LLMError("The model's answer wasn't in the expected format.") from exc

    numbers = {r.ticket.number for r in retrieved}
    answer, removed = check_citations(answer, numbers, own_number=ticket.number)

    warnings = []
    if removed:
        warnings.append(
            f"Removed {len(removed)} citation(s) to tickets that weren't retrieved: "
            + ", ".join(removed)
        )
    if weak and not answer.no_good_match:
        # Our similarity threshold wins over the model's own judgement.
        answer = answer.model_copy(update={"no_good_match": True})
        warnings.append("The closest past ticket was a weak match, so treat these steps with care.")

    cited = {c for step in answer.steps for c in step.citations}
    return Suggestion(
        id=uuid.uuid4().hex,
        ticket_number=ticket.number,
        answer=answer,
        sources=[
            Source(
                number=r.ticket.number,
                short_description=r.ticket.short_description,
                status=r.ticket.status,
                cosine=r.hit.cosine,
                rrf_score=r.hit.score,
                cited=r.ticket.number in cited,
            )
            for r in retrieved
        ],
        best_cosine=best,
        weak_match=weak,
        removed_citations=removed,
        warnings=warnings,
        model=reply.model,
        prompt_version=PROMPT_VERSION,
        usage=Usage(
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_usd=estimate_cost(reply, settings),
        ),
        timings=Timings(search_ms=search_ms, llm_ms=llm_ms, total_ms=search_ms + llm_ms),
    )


async def ask_ai(
    number: str,
    *,
    tickets: TicketRepository,
    suggestions: SuggestionRepository,
    embedder: Embedder,
    llm: LLM,
    settings: Settings,
) -> Suggestion:
    """The whole pipeline for one ticket: retrieve, ask, check, store."""
    started = time.perf_counter()
    ticket = await tickets.get(number)
    problem = await tickets.get_problem(number)
    if ticket is None or problem is None:
        raise TicketNotFound(number)

    # Same search as "Similar resolved tickets" on the ticket page (hybrid, resolved/closed only).
    stored = (
        problem.get("embedding") if problem.get("embedding_model") == embedder.model_id else None
    )
    hits = await search(
        tickets.tickets,
        embedder,
        text=problem_text(problem),
        k=settings.ask_top_k,
        exclude=number,
        query_vector=stored,
    )
    full = {t.number: t for t in await tickets.get_many([h.number for h in hits])}
    retrieved = [Retrieved(hit=h, ticket=full[h.number]) for h in hits if h.number in full]
    search_ms = round((time.perf_counter() - started) * 1000)

    suggestion = await suggest(llm, ticket, retrieved, settings, search_ms)
    await suggestions.add(suggestion)
    return suggestion
