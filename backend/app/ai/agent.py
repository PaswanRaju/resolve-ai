"""Ask AI: suggest a fix for a ticket, citing similar resolved tickets.

Two modes, measured against each other in step 8:

pipeline (step 5): a fixed retrieval-augmented generation (RAG) pipeline.
    ticket ─▶ hybrid search (top 5 resolved tickets) ─▶ prompt ─▶ one model call
           ─▶ JSON answer ─▶ citation check ─▶ stored in ai_suggestions ─▶ API

agent (step 5b): the same start, but the model may also call three read-only tools
(search_tickets, get_ticket, list_recent_incidents, see tools.py) before answering, at most
4 tool calls in total. It helps when the ticket's own words are vague and the first search
misses: the model can search again for the error message it spots.

Both end in the same citation check, "no good match" rule and storage. The pieces that don't
touch the database (`build_prompt`, `suggest`, `agent_suggest`) are separate from the one that
does (`ask_ai`), so they can be unit tested without MongoDB.
"""

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from app.ai.citations import check_citations
from app.ai.embeddings import Embedder
from app.ai.llm import (
    LLM,
    AgentTurn,
    Conversation,
    LLMError,
    LLMReply,
    ToolCall,
    ToolResult,
    ToolResults,
    UserMessage,
)
from app.ai.schemas import (
    ANSWER_SCHEMA,
    AIAnswer,
    AskMode,
    Source,
    Suggestion,
    Timings,
    ToolCallLog,
    Usage,
)
from app.ai.tools import RESOLVED, TOOLS, Seen, Toolbox
from app.cache import Cache
from app.config import Settings
from app.models.search import SearchHit
from app.models.ticket import Ticket
from app.ratelimit import CostBreaker
from app.repositories.suggestions import SuggestionRepository
from app.repositories.tickets import TicketRepository
from app.search.hybrid import cached_search, problem_text

logger = logging.getLogger(__name__)

PROMPTS = Path(__file__).parent / "prompts"
PROMPT_VERSION = "ask_v1"
SYSTEM_PROMPT = (PROMPTS / "ask_v1.md").read_text()
# The agent gets the same instructions plus a section about its tools.
AGENT_PROMPT_VERSION = "ask_v1+agent_v1"
AGENT_SYSTEM_PROMPT = SYSTEM_PROMPT + "\n\n" + (PROMPTS / "agent_v1.md").read_text()

# Progress events for streaming: emit("status", {...}). None means nobody is listening.
Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _no_emit(event: str, data: dict[str, Any]) -> None:
    return None


class Tools(Protocol):
    """What the agent loop needs from a toolbox (tools.Toolbox, or a stand-in in tests)."""

    seen: Seen

    async def run(self, call: ToolCall) -> ToolResult: ...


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


def build_prompt(
    ticket: Ticket, retrieved: list[Retrieved], weak_match: bool, agent: bool = False
) -> str:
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
            + (" You can search again with a better query first." if agent else "")
        )
    if agent:
        parts.append(
            "Suggest how to fix the new ticket, following your instructions. Cite only past "
            "ticket numbers shown above or returned by your tools."
        )
    else:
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


def _parse(text: str) -> AIAnswer:
    try:
        return AIAnswer.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as exc:
        # Can't happen with Claude's structured outputs; can with a small local model.
        raise LLMError("The model's answer wasn't in the expected format.") from exc


def _best_cosine(cosines: list[float | None]) -> float | None:
    known = [c for c in cosines if c is not None]
    return max(known) if known else None


def _finish(
    *,
    ticket: Ticket,
    answer: AIAnswer,
    sources: list[Source],
    citable: set[str],
    mentionable: set[str],
    best: float | None,
    settings: Settings,
    reply: LLMReply,
    mode: AskMode,
    prompt_version: str,
    timings: Timings,
    tool_calls: list[ToolCallLog] | None = None,
    llm_calls: int = 1,
) -> Suggestion:
    """The checks both modes share: citations, the weak-match rule, and the stored record."""
    weak = best is None or best < settings.ask_min_similarity
    answer, removed = check_citations(answer, citable, ticket.number, mentionable)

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
        sources=[s.model_copy(update={"cited": s.number in cited}) for s in sources],
        best_cosine=best,
        weak_match=weak,
        removed_citations=removed,
        warnings=warnings,
        model=reply.model,
        prompt_version=prompt_version,
        usage=Usage(
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_usd=estimate_cost(reply, settings),
        ),
        timings=timings,
        mode=mode,
        tool_calls=tool_calls or [],
        llm_calls=llm_calls,
    )


def _sources(retrieved: list[Retrieved]) -> list[Source]:
    return [
        Source(
            number=r.ticket.number,
            short_description=r.ticket.short_description,
            status=r.ticket.status,
            cosine=r.hit.cosine,
            rrf_score=r.hit.score,
        )
        for r in retrieved
    ]


async def suggest(
    llm: LLM,
    ticket: Ticket,
    retrieved: list[Retrieved],
    settings: Settings,
    search_ms: int = 0,
) -> Suggestion:
    """Pipeline mode: one model call. Returns a checked Suggestion (not stored yet)."""
    best = _best_cosine([r.hit.cosine for r in retrieved])
    weak = best is None or best < settings.ask_min_similarity

    prompt = build_prompt(ticket, retrieved, weak)
    started = time.perf_counter()
    reply = await llm.complete_json(prompt, system=SYSTEM_PROMPT, schema=ANSWER_SCHEMA)
    llm_ms = round((time.perf_counter() - started) * 1000)

    return _finish(
        ticket=ticket,
        answer=_parse(reply.text),
        sources=_sources(retrieved),
        citable={r.ticket.number for r in retrieved},
        mentionable=set(),
        best=best,
        settings=settings,
        reply=reply,
        mode=AskMode.PIPELINE,
        prompt_version=PROMPT_VERSION,
        timings=Timings(search_ms=search_ms, llm_ms=llm_ms, total_ms=search_ms + llm_ms),
    )


def _tool_summary(name: str, content: str) -> tuple[str, int | None]:
    """A one-line description of a tool result for the progress stream, and a result count."""
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return "error", None
    if "error" in data:
        return str(data["error"]), 0
    if name == "search_tickets":
        n = len(data["results"])
        return f"found {n} ticket{'s' if n != 1 else ''}", n
    if name == "get_ticket":
        return f"read {data['number']}", 1
    n = data["count"]
    return f"{n} ticket{'s' if n != 1 else ''} in the last {data['days']} days", n


async def agent_suggest(
    llm: LLM,
    ticket: Ticket,
    retrieved: list[Retrieved],
    toolbox: Tools,
    settings: Settings,
    search_ms: int = 0,
    emit: Emit = _no_emit,
) -> Suggestion:
    """Agent mode: a tool loop with at most `agent_max_tool_calls` tool calls.

    Each turn the model either asks for tools (we run them and send back the results) or gives
    its final answer. Once the tool budget is spent, the next turn has tools switched off, so
    the loop always ends. The worst case is max_tool_calls + 2 model calls.
    """
    max_calls = settings.agent_max_tool_calls
    initial_best = _best_cosine([r.hit.cosine for r in retrieved])
    initial_weak = initial_best is None or initial_best < settings.ask_min_similarity
    conversation: Conversation = [
        UserMessage(build_prompt(ticket, retrieved, initial_weak, agent=True))
    ]

    used = 0
    log: list[ToolCallLog] = []
    turns: list[AgentTurn] = []
    answer: AIAnswer | None = None
    started = time.perf_counter()
    with llm.session():
        while answer is None:
            allow = used < max_calls
            if len(turns) > max_calls + 1:
                raise LLMError("The agent didn't finish within its turn limit.")
            turn = await llm.tool_turn(
                conversation,
                system=AGENT_SYSTEM_PROMPT,
                tools=TOOLS,
                schema=ANSWER_SCHEMA,
                allow_tools=allow,
            )
            turns.append(turn)
            conversation.append(turn)

            if not turn.tool_calls:
                try:
                    answer = _parse(turn.text)
                except LLMError:
                    if not allow:
                        raise
                    # A local model sometimes answers in prose while tools are on. Ask once
                    # more with tools off, which is when the JSON schema is enforced.
                    conversation.append(UserMessage("Now give your final answer as JSON only."))
                    used = max_calls
                continue

            results = []
            for call in turn.tool_calls:
                if used >= max_calls:
                    # Every call needs a result, even ones over the budget.
                    results.append(
                        ToolResult(call, "Tool call limit reached. Answer now.", is_error=True)
                    )
                    continue
                used += 1
                await emit("tool", {"name": call.name, "arguments": call.arguments})
                t0 = time.perf_counter()
                result = await toolbox.run(call)
                summary, count = _tool_summary(call.name, result.content)
                if result.is_error:
                    summary, count = result.content[:200], None
                log.append(
                    ToolCallLog(
                        name=call.name,
                        arguments=call.arguments,
                        result_count=count,
                        is_error=result.is_error,
                        ms=round((time.perf_counter() - t0) * 1000),
                    )
                )
                await emit("tool_result", {"name": call.name, "summary": summary})
                results.append(result)
            conversation.append(ToolResults(results))
    llm_ms = round((time.perf_counter() - started) * 1000)

    # Everything the model was shown: the first search, plus what its tools returned.
    seen = toolbox.seen
    sources = _sources(retrieved)
    known = {s.number for s in sources}
    for hit in seen.hits.values():
        if hit.number not in known:
            known.add(hit.number)
            sources.append(
                Source(
                    number=hit.number,
                    short_description=hit.short_description,
                    status=hit.status,
                    cosine=hit.cosine,
                    rrf_score=hit.score,
                    via="search_tickets",
                )
            )
    for t in seen.tickets.values():
        if t.number not in known and t.status in RESOLVED:
            known.add(t.number)
            sources.append(
                Source(
                    number=t.number,
                    short_description=t.short_description,
                    status=t.status,
                    via="get_ticket",
                )
            )

    reply = LLMReply(
        text=turns[-1].text,
        model=turns[-1].model,
        input_tokens=sum(t.input_tokens for t in turns),
        output_tokens=sum(t.output_tokens for t in turns),
    )
    return _finish(
        ticket=ticket,
        answer=answer,
        sources=sources,
        citable={s.number for s in sources},
        mentionable=seen.mentioned,
        best=_best_cosine([s.cosine for s in sources]),
        settings=settings,
        reply=reply,
        mode=AskMode.AGENT,
        prompt_version=AGENT_PROMPT_VERSION,
        timings=Timings(search_ms=search_ms, llm_ms=llm_ms, total_ms=search_ms + llm_ms),
        tool_calls=log,
        llm_calls=len(turns),
    )


async def ask_ai(
    number: str,
    *,
    tickets: TicketRepository,
    suggestions: SuggestionRepository,
    embedder: Embedder,
    llm: LLM,
    settings: Settings,
    mode: AskMode = AskMode.PIPELINE,
    emit: Emit = _no_emit,
    cache: Cache | None = None,
    breaker: CostBreaker | None = None,
    fresh: bool = False,
) -> Suggestion:
    """The whole thing for one ticket: retrieve, ask (pipeline or agent), check, store.

    cache:   reuse an earlier answer when nothing that shaped it has changed (see app/cache.py).
    breaker: refuse to call the model once today's AI budget is used up. Cached answers are
             still served, because they cost nothing.
    fresh:   skip the answer cache ("Ask again"); the new answer replaces the cached one.
    """
    started = time.perf_counter()
    ticket = await tickets.get(number)
    problem = await tickets.get_problem(number)
    if ticket is None or problem is None:
        raise TicketNotFound(number)

    await emit("status", {"message": "Searching similar resolved tickets"})
    # Same search as "Similar resolved tickets" on the ticket page (hybrid, resolved/closed only).
    stored = (
        problem.get("embedding") if problem.get("embedding_model") == embedder.model_id else None
    )
    hits = await cached_search(
        cache,
        tickets.tickets,
        embedder,
        text=problem_text(problem),
        k=settings.ask_top_k,
        exclude=number,
        query_vector=stored,
        ttl_s=settings.search_cache_ttl_s,
    )
    full = {t.number: t for t in await tickets.get_many([h.number for h in hits])}
    retrieved = [Retrieved(hit=h, ticket=full[h.number]) for h in hits if h.number in full]
    search_ms = round((time.perf_counter() - started) * 1000)
    await emit(
        "status",
        {
            "message": f"Found {len(retrieved)} similar resolved ticket"
            + ("" if len(retrieved) == 1 else "s"),
            "best_cosine": _best_cosine([r.hit.cosine for r in retrieved]),
        },
    )

    # Everything that shapes the answer. If any of it changes, it's a different key.
    prompt_version = AGENT_PROMPT_VERSION if mode == AskMode.AGENT else PROMPT_VERSION
    key = [
        llm.model_id,
        prompt_version,
        mode.value,
        number,
        ticket.model_dump(
            mode="json",
            include={
                "short_description",
                "description",
                "category",
                "subcategory",
                "configuration_item",
                "work_notes",
            },
        ),
        [r.ticket.number for r in retrieved],
    ]
    # Redis keeps only the answer's id; MongoDB has the answer itself, with its latest feedback.
    if cache is not None and not fresh and (cached_id := await cache.get("answer", key)):
        if (earlier := await suggestions.get(cached_id)) is not None:
            suggestion = earlier.model_copy(update={"cached": True})
            await emit("status", {"message": "Found an answer from earlier (cached)"})
            _log(suggestion, cached=True, total_ms=_ms(started))
            return suggestion

    if breaker is not None:
        await breaker.check()  # raises BudgetExceeded once today's budget is used up
    await emit("status", {"message": f"Asking {llm.model_id}"})

    if mode == AskMode.AGENT:
        toolbox = Toolbox(tickets, embedder, exclude=number)
        suggestion = await agent_suggest(llm, ticket, retrieved, toolbox, settings, search_ms, emit)
    else:
        suggestion = await suggest(llm, ticket, retrieved, settings, search_ms)
    if breaker is not None:
        await breaker.add(suggestion.usage.cost_usd)
    await suggestions.add(suggestion)
    if cache is not None:
        await cache.set("answer", key, suggestion.id, settings.answer_cache_ttl_s)
    _log(suggestion, cached=False, total_ms=_ms(started))
    return suggestion


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _log(suggestion: Suggestion, *, cached: bool, total_ms: int) -> None:
    """One log line per Ask AI with the numbers worth tracking: tokens, cost, time per stage."""
    logger.info(
        "Ask AI",
        extra={
            "ticket": suggestion.ticket_number,
            "suggestion_id": suggestion.id,
            "mode": suggestion.mode.value,
            "cached": cached,
            "model": suggestion.model,
            "input_tokens": 0 if cached else suggestion.usage.input_tokens,
            "output_tokens": 0 if cached else suggestion.usage.output_tokens,
            "cost_usd": 0 if cached else suggestion.usage.cost_usd,
            "search_ms": suggestion.timings.search_ms,
            "llm_ms": 0 if cached else suggestion.timings.llm_ms,
            "total_ms": total_ms,
            "llm_calls": 0 if cached else suggestion.llm_calls,
            "tool_calls": len(suggestion.tool_calls),
            "best_cosine": suggestion.best_cosine,
        },
    )
