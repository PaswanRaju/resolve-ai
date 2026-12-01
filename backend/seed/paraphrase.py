"""Pass 2 (optional): rewrite generated tickets with an LLM so they read less like templates.

Pass 1 reuses a small set of sentences, so many VPN tickets say exactly the same thing. That
makes keyword search look as good as semantic search. Pass 2 asks a model to rewrite each
ticket's caller text and work notes in new words, while keeping the facts. The hidden labels
are copied unchanged, so the ground truth stays correct.

    python -m seed.paraphrase data/tickets.jsonl data/tickets.paraphrased.jsonl

Uses LLM_PROVIDER (default: a local Ollama model). Tickets the model fails on are kept as they
were, and counted in the summary.
"""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from app.ai.llm import LLM, get_llm
from app.config import get_settings

SYSTEM = (
    "You rewrite IT support tickets so they sound like different real people wrote them. "
    "Keep every technical fact, error message, product name and fix step. Do not add new "
    "facts or change the cause. Callers write casually, sometimes with typos and abbreviations "
    "(for example 'GP' for GlobalProtect). Engineers write short, factual notes. "
    "Reply with JSON only."
)


def build_prompt(ticket: dict[str, Any]) -> str:
    original = {
        "short_description": ticket["short_description"],
        "description": ticket["description"],
        "work_notes": [n["body"] for n in ticket.get("work_notes", [])],
    }
    return (
        "Rewrite this ticket. Return JSON with the same keys, and the same number of "
        "work_notes in the same order.\n\n" + json.dumps(original, indent=2)
    )


def apply_rewrite(ticket: dict[str, Any], reply: str) -> dict[str, Any]:
    """Return a copy of the ticket with the rewritten text. Raises ValueError if unusable."""
    data = json.loads(reply)
    short, description = data.get("short_description"), data.get("description")
    notes = data.get("work_notes", [])
    old_notes = ticket.get("work_notes", [])
    if not isinstance(short, str) or not 5 <= len(short.strip()) <= 160:
        raise ValueError("bad short_description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("bad description")
    if len(notes) != len(old_notes) or not all(isinstance(n, str) and n.strip() for n in notes):
        raise ValueError("work_notes don't match the original")
    out = dict(ticket)
    out["short_description"] = short.strip()
    out["description"] = description.strip()
    out["work_notes"] = [
        {**old, "body": new.strip()} for old, new in zip(old_notes, notes, strict=True)
    ]
    return out


async def paraphrase_all(
    tickets: list[dict[str, Any]], llm: LLM, concurrency: int = 4
) -> tuple[list[dict[str, Any]], int]:
    """Rewrite every ticket. Returns the new tickets and how many failed (kept unchanged)."""
    sem = asyncio.Semaphore(concurrency)
    failures = 0

    async def one(ticket: dict[str, Any]) -> dict[str, Any]:
        nonlocal failures
        async with sem:
            try:
                reply = await llm.complete(build_prompt(ticket), system=SYSTEM, json_output=True)
                return apply_rewrite(ticket, reply)
            except Exception:  # bad JSON, model error, timeout: keep the original ticket
                failures += 1
                return ticket

    results = await asyncio.gather(*(one(t) for t in tickets))
    return list(results), failures


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Rewrite generated tickets with an LLM.")
    parser.add_argument("infile", type=Path)
    parser.add_argument("outfile", type=Path)
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args(argv)

    tickets = [json.loads(line) for line in args.infile.open()]
    llm = get_llm(get_settings())
    rewritten, failures = asyncio.run(paraphrase_all(tickets, llm, args.concurrency))
    with args.outfile.open("w") as f:
        for t in rewritten:
            f.write(json.dumps(t) + "\n")
    print(f"Rewrote {len(tickets) - failures} of {len(tickets)} tickets ({failures} kept as-is)")


if __name__ == "__main__":
    main()
