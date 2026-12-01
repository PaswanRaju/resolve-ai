"""The Redis Streams job queue: acknowledge, retry, dead-letter, crash recovery.

The queue tests need only Redis. The last test also needs MongoDB: it checks that resolving a
ticket through the API queues a job, and that the worker's handler embeds it.
"""

import asyncio

from app.config import get_settings
from app.worker.queue import JobQueue, Worker
from tests.redis_helpers import with_redis

STREAM, GROUP, DEAD = "test:jobs", "test:workers", "test:jobs:dead"


def make_worker(r, handlers, name="w1", retry_after_ms=0):
    return Worker(
        r,
        handlers,
        consumer=name,
        max_attempts=3,
        retry_after_ms=retry_after_ms,
        stream=STREAM,
        group=GROUP,
        dead_letter=DEAD,
    )


def test_a_job_runs_once_and_is_acknowledged() -> None:
    done = []

    async def go(r):
        async def hello(name):
            done.append(name)

        worker = make_worker(r, {"hello": hello})
        await worker.setup()
        await JobQueue(r, STREAM).enqueue("hello", name="Raju")
        assert await worker.run_once(block_ms=100) == 1
        assert await worker.run_once(block_ms=100) == 0  # nothing left
        return (await r.xpending(STREAM, GROUP))["pending"]

    assert with_redis(go) == 0
    assert done == ["Raju"]


def test_a_failing_job_is_retried_then_dead_lettered() -> None:
    attempts = []

    async def go(r):
        async def flaky(n):
            attempts.append(n)
            raise RuntimeError("model unavailable")

        worker = make_worker(r, {"flaky": flaky})
        await worker.setup()
        await JobQueue(r, STREAM).enqueue("flaky", n=1)
        for _ in range(5):
            await worker.run_once(block_ms=100)
        dead = await r.xrange(DEAD)
        return dead, (await r.xpending(STREAM, GROUP))["pending"]

    dead, pending = with_redis(go)
    assert attempts == [1, 1, 1]  # max_attempts, then no more
    assert len(dead) == 1 and pending == 0
    fields = dead[0][1]
    assert fields[b"kind"] == b"flaky" and fields[b"attempts"] == b"3"
    assert b"model unavailable" in fields[b"error"]


def test_a_job_that_succeeds_on_retry_is_not_dead_lettered() -> None:
    calls = []

    async def go(r):
        async def second_time_lucky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("blip")

        worker = make_worker(r, {"job": second_time_lucky})
        await worker.setup()
        await JobQueue(r, STREAM).enqueue("job")
        await worker.run_once(block_ms=100)
        await worker.run_once(block_ms=100)
        return await r.xlen(DEAD), (await r.xpending(STREAM, GROUP))["pending"]

    assert with_redis(go) == (0, 0)
    assert len(calls) == 2


def test_an_unknown_job_goes_straight_to_dead_letters() -> None:
    async def go(r):
        worker = make_worker(r, {})
        await worker.setup()
        await JobQueue(r, STREAM).enqueue("nope")
        await worker.run_once(block_ms=100)
        return await r.xlen(DEAD)

    assert with_redis(go) == 1


def test_a_crashed_workers_job_is_picked_up_by_another() -> None:
    done = []

    async def go(r):
        async def job():
            done.append("ok")

        # Worker A takes the job and "crashes" (reads it but never handles or acknowledges it).
        crashed = make_worker(r, {"job": job}, name="A")
        await crashed.setup()
        await JobQueue(r, STREAM).enqueue("job")
        await r.xreadgroup(GROUP, "A", {STREAM: ">"}, count=1)
        survivor = make_worker(r, {"job": job}, name="B", retry_after_ms=50)
        assert await survivor.run_once(block_ms=10) == 0  # too soon: A might still be working
        await asyncio.sleep(0.1)
        assert await survivor.run_once(block_ms=10) == 1  # B claims and runs it
        return (await r.xpending(STREAM, GROUP))["pending"]

    assert with_redis(go) == 0
    assert done == ["ok"]


# ------------------------------------------------------------ with the API (needs MongoDB)


def test_resolving_queues_an_embed_job_that_the_worker_runs(client, new_ticket, monkeypatch):
    from app.ai.embeddings import FakeEmbedder
    from app.repositories.tickets import TicketRepository
    from app.worker.jobs import JobContext, handlers
    from app.worker.queue import STREAM as JOBS

    monkeypatch.setattr(get_settings(), "background_jobs", "redis")
    t = new_ticket()
    res = client.post(
        f"/tickets/{t['number']}/resolve", json={"resolution_notes": "Reinstalled the client."}
    )
    assert res.status_code == 200

    async def go():
        from pymongo import AsyncMongoClient
        from redis.asyncio import Redis

        from app.cache import Cache

        settings = get_settings()
        r = Redis.from_url(settings.redis_url)
        mongo = AsyncMongoClient(settings.mongo_uri)
        try:
            repo = TicketRepository(mongo[settings.mongo_db])
            # Two jobs: one from opening the ticket, one from resolving it.
            jobs = await r.xrange(JOBS)
            kinds = [(f[b"kind"], b"true" in f[b"payload"]) for _, f in jobs]
            worker = Worker(r, handlers(JobContext(repo, FakeEmbedder(), Cache(r))))
            await worker.setup()
            await worker.run_once(block_ms=100)
            problem = await repo.get_problem(t["number"])
            return kinds, problem, await Cache(r).search_generation()
        finally:
            await r.aclose()
            await mongo.close()

    kinds, problem, generation = asyncio.run(go())
    assert kinds == [(b"embed_ticket", False), (b"embed_ticket", True)]
    assert problem["embedding_model"] == FakeEmbedder().model_id and problem["embedding"]
    assert generation == 1  # cached searches are dropped: the new fix shows up straight away
