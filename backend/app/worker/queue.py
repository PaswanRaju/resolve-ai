"""A small job queue on Redis Streams, with retries and a dead-letter stream.

A Redis Stream is an append-only log. The API adds a job with XADD. Workers read it as a
*consumer group* (XREADGROUP): each job goes to one worker in the group, and stays in the
group's "pending" list until that worker acknowledges it (XACK).

That pending list is what makes it safe:
  - A worker crashes mid-job: the job is never acknowledged. After `retry_after_ms`, another
    worker (or the same one, restarted) claims it with XAUTOCLAIM and runs it again.
  - A job fails: it isn't acknowledged either, so it's retried the same way. Redis counts how
    many times each job was delivered; after `max_attempts` the job is copied to a dead-letter
    stream (jobs:dead) with the error, and acknowledged so it stops coming back.

So every job runs *at least once*. Handlers must therefore be safe to run twice (idempotent):
embedding a ticket twice just writes the same vector again.

Why not Celery? We already run Redis, this is about 150 lines, and it shows the ideas every job
queue is built on: consumer groups, acknowledgements, retries and dead letters.
"""

import asyncio
import json
import logging
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

logger = logging.getLogger(__name__)

STREAM = "jobs"
DEAD_LETTER = "jobs:dead"
GROUP = "workers"
MAX_STREAM_LENGTH = 10_000  # old, acknowledged jobs are trimmed beyond this

Handler = Callable[..., Awaitable[None]]


class JobQueue:
    """The producer side: what the API uses to add jobs."""

    def __init__(self, redis: Redis, stream: str = STREAM) -> None:
        self.redis = redis
        self.stream = stream

    async def enqueue(self, kind: str, **payload: Any) -> str:
        job_id = await self.redis.xadd(
            self.stream,
            {"kind": kind, "payload": json.dumps(payload), "enqueued_at": str(time.time())},
            maxlen=MAX_STREAM_LENGTH,
            approximate=True,  # "~": trimming whole blocks is much cheaper than exact trimming
        )
        return job_id.decode() if isinstance(job_id, bytes) else job_id


class Worker:
    """The consumer side: reads jobs, runs their handler, acknowledges or retries them."""

    def __init__(
        self,
        redis: Redis,
        handlers: Mapping[str, Handler],
        *,
        consumer: str | None = None,
        max_attempts: int = 3,
        retry_after_ms: int = 30_000,
        stream: str = STREAM,
        group: str = GROUP,
        dead_letter: str = DEAD_LETTER,
    ) -> None:
        self.redis = redis
        self.handlers = handlers
        # A unique name per worker process, so Redis knows who holds which pending job.
        self.consumer = consumer or f"{socket.gethostname()}-{id(self)}"
        self.max_attempts = max_attempts
        self.retry_after_ms = retry_after_ms
        self.stream = stream
        self.group = group
        self.dead_letter = dead_letter

    async def setup(self) -> None:
        """Create the consumer group (and the stream) if they don't exist yet."""
        try:
            await self.redis.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):  # BUSYGROUP: it already exists, which is fine
                raise

    async def run_once(self, block_ms: int = 5000, count: int = 10) -> int:
        """Handle one batch: first jobs to retry, otherwise new jobs. Returns how many ran."""
        # Jobs some worker took but didn't acknowledge for retry_after_ms: failed or crashed.
        _, messages, *_ = await self.redis.xautoclaim(
            self.stream, self.group, self.consumer, self.retry_after_ms, "0-0", count=count
        )
        if not messages:
            # ">" means "jobs never delivered to anyone in this group".
            batches = await self.redis.xreadgroup(
                self.group, self.consumer, {self.stream: ">"}, count=count, block=block_ms
            )
            messages = [m for _, stream_messages in batches or [] for m in stream_messages]
        for job_id, fields in messages:
            await self._handle(job_id, fields)
        return len(messages)

    async def run(self, stop: asyncio.Event) -> None:
        await self.setup()
        logger.info("Worker %s waiting for jobs on %s", self.consumer, self.stream)
        while not stop.is_set():
            try:
                await self.run_once()
            except Exception:
                logger.exception("Worker loop error; retrying in 1 s")
                await asyncio.sleep(1)

    async def _handle(self, job_id: bytes, fields: Mapping[bytes, bytes]) -> None:
        kind = fields.get(b"kind", b"").decode()
        started = time.perf_counter()
        try:
            handler = self.handlers.get(kind)
            if handler is None:
                raise LookupError(f"No handler for job kind {kind!r}")
            await handler(**json.loads(fields.get(b"payload", b"{}")))
        except Exception as exc:
            await self._failed(job_id, fields, kind, exc, permanent=isinstance(exc, LookupError))
            return
        await self.redis.xack(self.stream, self.group, job_id)
        logger.info(
            "Job done",
            extra={"job_id": _s(job_id), "kind": kind, "ms": _ms(started)},
        )

    async def _failed(
        self,
        job_id: bytes,
        fields: Mapping[bytes, bytes],
        kind: str,
        exc: Exception,
        permanent: bool,
    ) -> None:
        # How many times this job has been handed out, including this one.
        [pending] = await self.redis.xpending_range(
            self.stream, self.group, min=job_id, max=job_id, count=1
        )
        attempts = pending["times_delivered"]
        if not permanent and attempts < self.max_attempts:
            # Not acknowledged: XAUTOCLAIM picks it up again after retry_after_ms.
            logger.warning(
                "Job failed, will retry",
                extra={"job_id": _s(job_id), "kind": kind, "attempt": attempts, "error": str(exc)},
            )
            return
        # Give up: keep a copy with the error for a human to look at, then acknowledge it.
        await self.redis.xadd(
            self.dead_letter,
            {
                **{k.decode(): v for k, v in fields.items()},
                "job_id": job_id,
                "error": f"{type(exc).__name__}: {exc}",
                "attempts": attempts,
                "failed_at": str(time.time()),
            },
            maxlen=MAX_STREAM_LENGTH,
            approximate=True,
        )
        await self.redis.xack(self.stream, self.group, job_id)
        logger.error(
            "Job moved to dead-letter stream",
            extra={"job_id": _s(job_id), "kind": kind, "attempts": attempts, "error": str(exc)},
        )


def _s(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
