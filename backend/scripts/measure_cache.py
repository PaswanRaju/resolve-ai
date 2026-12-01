"""Measure what the Redis caches save, on the seeded database.

    python -m scripts.measure_cache                   30 tickets, prints a table
    python -m scripts.measure_cache --out cache.md    also write the table to a file

For N tickets it asks Ask AI twice: the first ask skips the answer cache (search + model call
+ storing the answer), the second is answered from the cache. It does the same for similar-ticket
search (POST /search with each ticket's title, before and after the search cache has it).

Every request goes through the real API in this process (FastAPI's TestClient): login check,
rate limit, MongoDB and Redis round trips. The model is the *fake* one, which answers instantly
and costs nothing, so "uncached" here is everything except the model's own time. With Claude on
Bedrock, add its several seconds to the uncached number; the cached number stays the same.

Needs the seeded, embedded database (make seed) and Redis. CI runs it after the retrieval eval.
"""

import argparse
import os
import secrets
import statistics
import time

# Set before the app is imported: fake model, a throwaway demo login, no limits in the way.
os.environ["LLM_PROVIDER"] = "fake"
os.environ["DEMO_ENGINEER_PASSWORD"] = secrets.token_urlsafe(16)
os.environ.setdefault("ASK_PER_MINUTE", "100000")
os.environ.setdefault("ASK_PER_DAY", "100000")
os.environ.setdefault("DAILY_AI_BUDGET_USD", "100000")
os.environ.setdefault("BACKGROUND_JOBS", "inline")
os.environ.setdefault("LOG_JSON", "false")

import logging  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app.cache import Cache  # noqa: E402
from app.main import app  # noqa: E402


def timed(call) -> tuple[float, object]:
    started = time.perf_counter()
    res = call()
    ms = (time.perf_counter() - started) * 1000
    assert res.status_code == 200, res.text
    return ms, res.json()


def pct(values: list[float], q: float) -> float:
    return statistics.quantiles(values, n=100, method="inclusive")[round(q * 100) - 1]


def row(name: str, miss: list[float], hit: list[float]) -> str:
    return (
        f"| {name} | {statistics.median(miss):.0f} ms | {pct(miss, 0.95):.0f} ms "
        f"| {statistics.median(hit):.1f} ms | {pct(hit, 0.95):.1f} ms "
        f"| {statistics.median(miss) / statistics.median(hit):.0f}x |"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--n", type=int, default=30)
    parser.add_argument("--out", help="also write the markdown table here")
    args = parser.parse_args()
    logging.getLogger().setLevel(logging.WARNING)

    with TestClient(app) as client:
        token = client.post("/auth/demo/engineer").json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        tickets = client.get("/tickets", params={"limit": args.n}).json()["items"]
        assert tickets, "No tickets: run `make seed` first"

        # Start from cold search results without wiping anyone's cache: a new search
        # generation means every earlier cached search is ignored.
        client.portal.call(Cache(app.state.connections.redis).bump_search_generation)

        ask_miss, ask_hit, search_miss, search_hit = [], [], [], []
        client.post(f"/tickets/{tickets[0]['number']}/ask", params={"fresh": "true"})  # warm-up
        for t in tickets:
            url = f"/tickets/{t['number']}/ask"
            ms, first = timed(lambda url=url: client.post(url, params={"fresh": "true"}))
            ask_miss.append(ms)
            ms, second = timed(lambda url=url: client.post(url))
            assert second["cached"] and second["id"] == first["id"]
            ask_hit.append(ms)

            body = {"q": t["short_description"], "k": 10}
            ms, _ = timed(lambda body=body: client.post("/search", json=body))
            search_miss.append(ms)
            ms, _ = timed(lambda body=body: client.post("/search", json=body))
            search_hit.append(ms)

    table = "\n".join(
        [
            f"### Redis cache: {len(tickets)} tickets, uncached vs cached (fake model)",
            "",
            "| Request | Uncached p50 | Uncached p95 | Cached p50 | Cached p95 | Speed-up |",
            "| --- | --- | --- | --- | --- | --- |",
            row("Ask AI (pipeline)", ask_miss, ask_hit),
            row("Search (hybrid, k=10)", search_miss, search_hit),
            "",
            "Uncached Ask AI excludes the model's own time (the fake model answers instantly).",
            "",
        ]
    )
    print(table)
    if args.out:
        with open(args.out, "w") as f:
            f.write(table)


if __name__ == "__main__":
    main()
