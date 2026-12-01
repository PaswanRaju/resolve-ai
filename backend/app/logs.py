"""Structured (JSON) logs with a request ID on every line.

Each request gets an ID (taken from an incoming X-Request-ID header, or a new one). It goes into
a context variable, so every log line written while handling that request carries it, even from
deep inside the search or model code, without passing it around. The ID is also sent back in the
X-Request-ID response header: when a user reports a problem, that ID finds every related line.

Extra fields go in with `logger.info("Ask AI", extra={"tokens": 1234, "cost_usd": 0.01})`.
"""

import json
import logging
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import FastAPI, Request

from app.config import get_settings

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

# Attributes every LogRecord has; anything else on a record came from `extra=` and is logged.
_STANDARD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if rid := request_id.get():
            line["request_id"] = rid
        line.update({k: v for k, v in vars(record).items() if k not in _STANDARD})
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    if get_settings().log_json:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    # Our middleware writes one line per request, with more detail than uvicorn's access log.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


access_log = logging.getLogger("app.access")


def add_request_logging(app: FastAPI) -> None:
    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if 0 < len(incoming) <= 64 else uuid.uuid4().hex[:16]
        token = request_id.set(rid)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            request_id.reset(token)
        response.headers["X-Request-ID"] = rid
        if request.url.path != "/health":  # Docker checks it every 10 seconds
            user = getattr(request.state, "user", None)
            access_log.info(
                "%s %s %s",
                request.method,
                request.url.path,
                response.status_code,
                extra={
                    "request_id": rid,
                    "status": response.status_code,
                    "ms": round((time.perf_counter() - started) * 1000),
                    "user": user.username if user else None,
                },
            )
        return response
