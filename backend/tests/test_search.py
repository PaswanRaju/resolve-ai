"""Similar-ticket search.

Unit tests (RRF, problem text, embedders) need nothing running.
Integration tests run on Atlas Local (MongoDB + its search process) with FakeEmbedder. Search
indexes take a few seconds to build, so this module builds them once and shares one small
dataset between its tests, instead of dropping the database for every test.
"""

import asyncio
import io
import json
import time

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.operations import SearchIndexModel

from app.ai.embeddings import BedrockTitanEmbedder, FakeEmbedder
from app.config import get_settings
from app.main import app
from app.search.hybrid import problem_text, rrf
from app.search.indexes import (
    TEXT_INDEX,
    VECTOR_INDEX,
    text_index_definition,
    vector_index_definition,
)

# ---------------------------------------------------------------- unit tests


def test_rrf_rewards_agreement_between_lists() -> None:
    fused = rrf({"vector": ["a", "b", "c"], "keyword": ["c", "d", "a"]})
    ids = [doc_id for doc_id, _ in fused]
    # "a" is 1st and 3rd, "c" is 3rd and 1st: both beat "b" (2nd in one list only).
    assert set(ids[:2]) == {"a", "c"}
    assert ids[2:] == ["b", "d"]
    assert fused[0][1] == pytest.approx(1 / 61 + 1 / 63)


def test_rrf_single_list_keeps_its_order() -> None:
    assert [d for d, _ in rrf({"vector": ["x", "y", "z"]})] == ["x", "y", "z"]


def test_problem_text_leaves_out_the_fix() -> None:
    ticket = {
        "short_description": "VPN drops",
        "description": "GlobalProtect disconnects at home",
        "category": "network",
        "subcategory": "vpn",
        "configuration_item": "GlobalProtect 6.2",
        "resolution_notes": "Reinstalled the client",
        "work_notes": [{"body": "Checked logs"}],
    }
    text = problem_text(ticket)
    assert "GlobalProtect disconnects" in text
    assert "network / vpn" in text
    assert "GlobalProtect 6.2" in text
    assert "Reinstalled" not in text and "Checked logs" not in text


def test_fake_embedder_is_deterministic_and_normalised() -> None:
    embedder = FakeEmbedder(dimensions=32)
    a, b, c = asyncio.run(embedder.embed(["VPN drops at home", "VPN drops at home", "printer jam"]))
    assert a == b
    assert len(a) == 32
    assert sum(x * x for x in a) == pytest.approx(1.0)

    def cosine(u: list[float], v: list[float]) -> float:
        return sum(x * y for x, y in zip(u, v, strict=True))

    [d] = asyncio.run(embedder.embed(["VPN drops in the office"]))
    assert cosine(a, d) > cosine(a, c)


def test_titan_request_format() -> None:
    sent = []

    class StubBedrock:
        def invoke_model(self, modelId: str, body: str) -> dict:
            sent.append((modelId, json.loads(body)))
            return {"body": io.BytesIO(json.dumps({"embedding": [0.1, 0.2]}).encode())}

    embedder = BedrockTitanEmbedder("amazon.titan-embed-text-v2:0", 1024, client=StubBedrock())
    vectors = asyncio.run(embedder.embed(["one", "two"]))
    assert vectors == [[0.1, 0.2], [0.1, 0.2]]
    assert sorted(body["inputText"] for _, body in sent) == ["one", "two"]
    assert all(body["dimensions"] == 1024 and body["normalize"] for _, body in sent)


# --------------------------------------------------------- integration tests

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

    with TestClient(app) as client:
        numbers = {}
        for short, description, category, fix in RESOLVED:
            body = {"short_description": short, "description": description}
            body |= {"category": category, "caller": "test"}
            number = client.post("/tickets", json=body).json()["number"]
            res = client.post(
                f"/tickets/{number}/resolve", json={"resolution_notes": fix, "resolved_by": "it"}
            )
            assert res.status_code == 200
            numbers[short] = number
        for short in ("VPN disconnects on my home network", "VPN dropping at home again"):
            body = {"short_description": short, "description": "VPN drops at home on Wi-Fi."}
            body |= {"category": "network", "caller": "test"}
            numbers[short] = client.post("/tickets", json=body).json()["number"]

        # The search process indexes new data a moment after it's written.
        def synced() -> bool:
            vec = client.post("/search", json={"q": "VPN drops", "k": 10, "mode": "vector"})
            kw = client.post("/search", json={"q": "0x80070005", "mode": "keyword"})
            return len(vec.json()["hits"]) == len(RESOLVED) and len(kw.json()["hits"]) == 1

        _wait(synced, "search indexes to catch up with the test data")
        yield client, numbers

    sync.drop_database(settings.mongo_db)
    sync.close()


def test_embedding_is_stored_but_never_returned(search_client) -> None:
    client, numbers = search_client
    number = numbers["Printer queue stuck"]
    settings = get_settings()
    with MongoClient(settings.mongo_uri) as sync:
        doc = sync[settings.mongo_db].tickets.find_one({"number": number})
    assert len(doc["embedding"]) == FakeEmbedder().dimensions
    assert doc["embedding_model"] == FakeEmbedder().model_id

    ticket = client.get(f"/tickets/{number}").json()
    listed = client.get("/tickets").json()["items"]
    for t in [ticket, *listed]:
        assert "embedding" not in t and "embedding_model" not in t


def test_similar_finds_resolved_vpn_tickets_only(search_client) -> None:
    client, numbers = search_client
    me = numbers["VPN disconnects on my home network"]
    other_open = numbers["VPN dropping at home again"]
    res = client.get(f"/tickets/{me}/similar?k=3")
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "hybrid"
    found = [h["number"] for h in body["hits"]]
    vpn = {
        numbers["VPN disconnects every 10 minutes"],
        numbers["VPN keeps dropping when working from home"],
    }
    assert set(found[:2]) == vpn
    assert me not in found  # never itself
    assert other_open not in found  # only resolved or closed tickets
    top = body["hits"][0]
    assert top["status"] == "resolved" and top["resolution_notes"]
    assert set(top["found_by"]) == {"vector", "keyword"}
    assert top["vector_rank"] and top["keyword_rank"]


def test_keyword_mode_finds_exact_error_codes(search_client) -> None:
    client, numbers = search_client
    res = client.post("/search", json={"q": "getting 0x80070005", "mode": "keyword"})
    hits = res.json()["hits"]
    assert [h["number"] for h in hits] == [numbers["Update fails with access denied"]]
    assert hits[0]["found_by"] == ["keyword"] and hits[0]["vector_rank"] is None


def test_vector_mode_ranks_by_meaning(search_client) -> None:
    client, numbers = search_client
    res = client.post(
        "/search", json={"q": "print jobs stuck in the printer queue", "k": 2, "mode": "vector"}
    )
    hits = res.json()["hits"]
    assert len(hits) == 2
    assert hits[0]["number"] == numbers["Printer queue stuck"]
    assert hits[0]["found_by"] == ["vector"]
    assert 0 < hits[1]["score"] <= hits[0]["score"] <= 1


def test_search_validation_and_missing_ticket(search_client) -> None:
    client, _ = search_client
    assert client.post("/search", json={"q": "x"}).status_code == 422
    assert client.post("/search", json={"q": "vpn", "mode": "magic"}).status_code == 422
    assert client.get("/tickets/INC0099999/similar").status_code == 404


def test_readiness_reports_search_indexes(search_client) -> None:
    client, _ = search_client
    assert client.get("/health/ready").json()["checks"]["search"] == "ok"
