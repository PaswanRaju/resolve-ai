"""Measure how well similar-ticket search finds the right past tickets.

    python -m scripts.eval_retrieval                      all three modes, k = 10
    python -m scripts.eval_retrieval --out results.md     also write the table to a file

For each of the 200 held-out queries (evals/data/queries.jsonl) we know the true root cause.
A search result is *relevant* when the past ticket has the same root cause, which we can check
because synthetic tickets carry hidden labels in MongoDB. Metrics, averaged over the queries:

  Hit@1, Hit@5  share of queries where a relevant ticket is the top result / in the top 5.
                (For "is the fix somewhere in what we show the agent", Hit@5 is the one to watch.)
  Precision@5   share of the top 5 results that are relevant.
  MRR@10        mean of 1 / (rank of the first relevant result), 0 if none in the top 10.
  Type Hit@5    looser: a ticket of the same problem *type* (archetype) is in the top 5.
  p50 latency   median time per search, including embedding the query.

Needs the seeded, embedded database (make seed), with the same EMBEDDING_PROVIDER as the app.
"""

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from pymongo import AsyncMongoClient

from app.ai.embeddings import get_embedder
from app.config import get_settings
from app.models.search import SearchMode
from app.search.hybrid import problem_text, search
from app.search.indexes import wait_until_queryable

QUERIES = Path(__file__).resolve().parents[2] / "evals" / "data" / "queries.jsonl"
K = 10


def score_query(expected: dict[str, str], results: list[dict[str, str]]) -> dict[str, float]:
    """Metrics for one query. `results` are the labels of the hits, best first."""
    relevant = [r["root_cause_id"] == expected["root_cause_id"] for r in results]
    same_type = [r["archetype_id"] == expected["archetype_id"] for r in results]
    first = next((i for i, rel in enumerate(relevant[:K], start=1) if rel), None)
    return {
        "hit@1": float(any(relevant[:1])),
        "hit@5": float(any(relevant[:5])),
        "precision@5": sum(relevant[:5]) / 5,
        "mrr@10": 1 / first if first else 0.0,
        "type_hit@5": float(any(same_type[:5])),
    }


async def evaluate(modes: list[SearchMode], limit: int | None) -> dict[str, dict[str, float]]:
    settings = get_settings()
    embedder = get_embedder(settings)
    queries = [json.loads(line) for line in QUERIES.open()][:limit]
    client: AsyncMongoClient = AsyncMongoClient(settings.mongo_uri, serverSelectionTimeoutMS=5000)
    try:
        tickets = client[settings.mongo_db]["tickets"]
        await wait_until_queryable(tickets)
        summary: dict[str, dict[str, float]] = {}
        for mode in modes:
            rows: list[dict[str, float]] = []
            latencies: list[float] = []
            for q in queries:
                start = time.perf_counter()
                hits = await search(tickets, embedder, text=problem_text(q), mode=mode, k=K)
                latencies.append((time.perf_counter() - start) * 1000)
                labels = await _labels(tickets, [h.number for h in hits])
                rows.append(score_query(q["expected"], labels))
            summary[mode.value] = {
                metric: statistics.mean(r[metric] for r in rows) for metric in rows[0]
            }
            summary[mode.value]["p50_ms"] = statistics.median(latencies)
        summary["_meta"] = {
            "queries": len(queries),
            "corpus": await tickets.count_documents({}),
            "model": embedder.model_id,
        }
        return summary
    finally:
        await client.close()


async def _labels(tickets: Any, numbers: list[str]) -> list[dict[str, str]]:
    found = {
        d["number"]: d["labels"]
        async for d in tickets.find({"number": {"$in": numbers}}, {"number": 1, "labels": 1})
    }
    return [found[n] for n in numbers]


def to_markdown(summary: dict[str, dict[str, Any]]) -> str:
    meta = summary["_meta"]
    lines = [
        f"Retrieval on {meta['queries']} held-out queries, {meta['corpus']} tickets, "
        f"embedding model `{meta['model']}`",
        "",
        "| Mode | Hit@1 | Hit@5 | Precision@5 | MRR@10 | Type Hit@5 | p50 latency |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for mode, m in summary.items():
        if mode.startswith("_"):
            continue
        lines.append(
            f"| {mode} | {m['hit@1']:.1%} | {m['hit@5']:.1%} | {m['precision@5']:.1%} | "
            f"{m['mrr@10']:.3f} | {m['type_hit@5']:.1%} | {m['p50_ms']:.0f} ms |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate similar-ticket search.")
    parser.add_argument("--modes", nargs="+", type=SearchMode, default=list(SearchMode))
    parser.add_argument("--limit", type=int, help="only the first N queries (quick check)")
    parser.add_argument("--out", type=Path, help="also write the markdown table here")
    args = parser.parse_args(argv)

    summary = asyncio.run(evaluate(args.modes, args.limit))
    table = to_markdown(summary)
    print(table)
    if args.out:
        args.out.write_text(table)


if __name__ == "__main__":
    main()
