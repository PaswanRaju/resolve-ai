"""Health checks.

/health       liveness: the process is up. Used by Docker and the load balancer.
/health/ready readiness: MongoDB and Redis are reachable, the embedding model is loaded and
              the search indexes are built.
"""

from fastapi import APIRouter, Request, Response, status

from app.search.indexes import index_status

router = APIRouter(prefix="/health", tags=["health"])


@router.get("")
async def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def readiness(request: Request, response: Response) -> dict[str, object]:
    conns = request.app.state.connections
    checks: dict[str, str] = {}

    try:
        await conns.mongo.admin.command("ping")
        checks["mongo"] = "ok"
    except Exception:
        checks["mongo"] = "down"

    try:
        await conns.redis.ping()
        checks["redis"] = "ok"
    except Exception:
        checks["redis"] = "down"

    if request.app.state.embedder is None:
        checks["search"] = "no embedding model"
    elif checks["mongo"] == "ok":
        try:
            indexes = await index_status(conns.db["tickets"])
            not_ready = sorted({s for s in indexes.values() if s != "READY"})
            checks["search"] = "ok" if not not_ready else ", ".join(not_ready).lower()
        except Exception:
            checks["search"] = "down"
    else:
        checks["search"] = "down"

    healthy = all(v == "ok" for v in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if healthy else "degraded", "checks": checks}
