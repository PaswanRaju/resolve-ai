"""Shared test setup.

Ticket tests run against a real MongoDB and Redis (started by docker compose locally, and as
service containers in CI). Each test gets an empty test database and an empty Redis database
(number 15, so tests never touch the app's data in database 0).

The `client` fixture is logged in as the demo engineer. `auth_headers(client, "requester")`
gives the headers for another role.
"""

import os

# These must be set before the app is imported.
os.environ.setdefault("MONGO_DB", "resolve_ai_test")
os.environ.setdefault("EMBEDDING_PROVIDER", "fake")  # no model download in tests
# Building search indexes takes seconds and every test drops the database, so only the search
# tests build them, once per module (see test_search.py).
os.environ.setdefault("CREATE_SEARCH_INDEXES", "false")
os.environ.setdefault("LLM_PROVIDER", "fake")  # never call a real model in tests
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault("JWT_SECRET", "test-secret-not-for-production-0123456789")
os.environ.setdefault("DEMO_REQUESTER_PASSWORD", "requester-test-pw")
os.environ.setdefault("DEMO_ENGINEER_PASSWORD", "engineer-test-pw")
os.environ.setdefault("DEMO_ADMIN_PASSWORD", "admin-test-pw")
# Run background jobs in the backend process, so tests don't need a worker. The worker itself
# is tested in test_worker.py.
os.environ.setdefault("BACKGROUND_JOBS", "inline")
# Generous limits, so only the tests about limits hit them (they lower these themselves).
os.environ.setdefault("ASK_PER_MINUTE", "1000")
os.environ.setdefault("ASK_PER_DAY", "10000")
os.environ.setdefault("DAILY_AI_BUDGET_USD", "1000")
os.environ.setdefault("LOG_JSON", "false")

import time

import pytest
import redis
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.operations import SearchIndexModel

from app.ai.embeddings import FakeEmbedder
from app.config import get_settings
from app.main import app
from app.search.indexes import (
    TEXT_INDEX,
    VECTOR_INDEX,
    text_index_definition,
    vector_index_definition,
)


def flush_redis() -> None:
    with redis.Redis.from_url(get_settings().redis_url) as r:
        r.flushdb()


def auth_headers(client: TestClient, role: str) -> dict[str, str]:
    """Log in as the demo user with this role and return the Authorization header."""
    res = client.post(f"/auth/demo/{role}")
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture
def client():
    settings = get_settings()
    sync = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=2000)
    sync.drop_database(settings.mongo_db)
    flush_redis()
    with TestClient(app) as c:
        c.headers.update(auth_headers(c, "engineer"))
        yield c
    sync.drop_database(settings.mongo_db)
    sync.close()


@pytest.fixture
def new_ticket(client):
    """Create a ticket and return its JSON."""

    def _create(**overrides):
        body = {
            "short_description": "VPN disconnects every 10 minutes",
            "description": "GlobalProtect drops on home Wi-Fi since the last update.",
            "caller": "jdoe",
            "category": "network",
        }
        body.update(overrides)
        res = client.post("/tickets", json=body)
        assert res.status_code == 201, res.text
        return res.json()

    return _create


# ------------------------------------------------- search fixture (test_search.py, test_ask.py)
# Search indexes take a few seconds to build, so each module that needs them builds them once
# and shares one small dataset between its tests, instead of dropping the database every test.

RESOLVED = [
    (
        "VPN disconnects every 10 minutes",
        "GlobalProtect drops on home Wi-Fi since the last update.",
        "network",
        "Updated GlobalProtect to 6.2.1, which fixes the home Wi-Fi reconnect bug.",
    ),
    (
        "VPN keeps dropping when working from home",
        "My VPN connection drops every few minutes from home.",
        "network",
        "Router MTU was too high for the VPN tunnel. Set MTU to 1400 on the adapter.",
    ),
    (
        "Printer queue stuck",
        "Print jobs are stuck in the queue on the floor 3 printer.",
        "hardware",
        "Restarted the print spooler service and cleared the queue.",
    ),
    (
        "Update fails with access denied",
        "Windows update fails with error 0x80070005 on my laptop.",
        "software",
        "Reset Windows Update components and re-ran the update as admin.",
    ),
]


def _wait(condition, what: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError(f"Timed out waiting for {what}")
        time.sleep(0.5)


@pytest.fixture(scope="module")
def search_client():
    settings = get_settings()
    sync = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=2000)
    sync.drop_database(settings.mongo_db)
    db = sync[settings.mongo_db]
    db.create_collection("tickets")
    dims = FakeEmbedder().dimensions
    db.tickets.create_search_index(
        SearchIndexModel(vector_index_definition(dims), name=VECTOR_INDEX, type="vectorSearch")
    )
    db.tickets.create_search_index(
        SearchIndexModel(text_index_definition(), name=TEXT_INDEX, type="search")
    )
    _wait(
        lambda: (
            all(ix.get("queryable") for ix in db.tickets.list_search_indexes())
            and len(list(db.tickets.list_search_indexes())) == 2
        ),
        "search indexes to build",
        timeout=180,
    )

    flush_redis()
    with TestClient(app) as client:
        client.headers.update(auth_headers(client, "engineer"))
        numbers = {}
        for short, description, category, fix in RESOLVED:
            body = {"short_description": short, "description": description}
            body |= {"category": category, "caller": "test"}
            number = client.post("/tickets", json=body).json()["number"]
            res = client.post(f"/tickets/{number}/resolve", json={"resolution_notes": fix})
            assert res.status_code == 200
            numbers[short] = number
        for short in ("VPN disconnects on my home network", "VPN dropping at home again"):
            body = {"short_description": short, "description": "VPN drops at home on Wi-Fi."}
            body |= {"category": "network", "caller": "test"}
            numbers[short] = client.post("/tickets", json=body).json()["number"]
        # An open ticket unlike any resolved one, for Ask AI's "no good match".
        body = {"short_description": "Badge reader beeps twice", "caller": "test"}
        body |= {"description": "The badge reader at reception rejects every card."}
        numbers["Badge reader beeps twice"] = client.post("/tickets", json=body).json()["number"]

        # The search process indexes new data a moment after it's written.
        def synced() -> bool:
            flush_redis()  # each check must really search, not read the search cache
            vec = client.post("/search", json={"q": "VPN drops", "k": 10, "mode": "vector"})
            kw = client.post("/search", json={"q": "0x80070005", "mode": "keyword"})
            return len(vec.json()["hits"]) == len(RESOLVED) and len(kw.json()["hits"]) == 1

        _wait(synced, "search indexes to catch up with the test data")
        yield client, numbers

    sync.drop_database(settings.mongo_db)
    sync.close()
