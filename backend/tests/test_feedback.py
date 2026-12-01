"""Step 6 around Ask AI: the answer cache, rate limits, the daily budget, feedback and admin
stats. Uses the module-scoped search fixture (MongoDB Atlas Local + Redis)."""

import time

import pytest

from app.ai.llm import FakeLLM, fake_answer
from app.config import get_settings
from app.dependencies import get_llm
from app.main import app
from tests.conftest import auth_headers, flush_redis


class PaidFakeLLM(FakeLLM):
    """FakeLLM costs $0 (like a local model). This one is priced like a real model, so the
    budget and cost numbers have something to add up."""

    model_id = "paid-test-model"


@pytest.fixture
def ask(search_client, monkeypatch):
    client, numbers = search_client
    monkeypatch.setattr(get_settings(), "ask_min_similarity", 0.5)
    flush_redis()
    llm = PaidFakeLLM(fake_answer)
    app.dependency_overrides[get_llm] = lambda: llm
    yield client, numbers, llm
    app.dependency_overrides.pop(get_llm, None)


def test_a_repeat_ask_comes_from_the_cache(ask) -> None:
    client, numbers, llm = ask
    me = numbers["VPN disconnects on my home network"]

    first = client.post(f"/tickets/{me}/ask").json()
    started = time.perf_counter()
    second = client.post(f"/tickets/{me}/ask")
    cached_ms = (time.perf_counter() - started) * 1000

    assert second.status_code == 200
    second = second.json()
    assert not first["cached"] and second["cached"]
    assert second["id"] == first["id"] and second["answer"] == first["answer"]
    assert len(llm.prompts) == 1  # the model was called once
    assert cached_ms < 1000  # generous for CI; the real number is logged in the PR

    # "Ask again" skips the cache and makes a new answer, which the next ask then reuses.
    fresh = client.post(f"/tickets/{me}/ask", params={"fresh": "true"}).json()
    assert not fresh["cached"] and fresh["id"] != first["id"] and len(llm.prompts) == 2
    assert client.post(f"/tickets/{me}/ask").json()["id"] == fresh["id"]

    # Only real answers are stored, not cache hits.
    stored = client.get(f"/tickets/{me}/suggestions").json()["items"]
    assert [s["id"] for s in stored] == [fresh["id"], first["id"]]


def test_the_cache_is_per_mode(ask) -> None:
    client, numbers, _ = ask
    me = numbers["VPN dropping at home again"]
    pipeline = client.post(f"/tickets/{me}/ask", params={"mode": "pipeline"}).json()
    agent = client.post(f"/tickets/{me}/ask", params={"mode": "agent"}).json()
    assert not agent["cached"] and agent["id"] != pipeline["id"]


def test_the_eleventh_ask_in_a_minute_gets_429(ask, monkeypatch) -> None:
    client, numbers, _ = ask
    monkeypatch.setattr(get_settings(), "ask_per_minute", 10)
    me = numbers["VPN disconnects on my home network"]
    codes = [client.post(f"/tickets/{me}/ask").status_code for _ in range(11)]
    assert codes == [200] * 10 + [429]
    limited = client.post(f"/tickets/{me}/ask", params={"stream": "true"})
    assert limited.status_code == 429  # a plain 429 before streaming starts
    assert 1 <= int(limited.headers["Retry-After"]) <= 60

    # Limits are per user: the admin still has their own.
    admin = auth_headers(client, "admin")
    assert client.post(f"/tickets/{me}/ask", headers=admin).status_code == 200


def test_the_daily_budget_stops_model_calls_but_not_cached_answers(ask, monkeypatch) -> None:
    client, numbers, llm = ask
    me = numbers["VPN disconnects on my home network"]
    first = client.post(f"/tickets/{me}/ask").json()
    assert first["usage"]["cost_usd"] > 0
    # Today's spend is now above a budget this small.
    monkeypatch.setattr(get_settings(), "daily_ai_budget_usd", first["usage"]["cost_usd"] / 2)

    assert client.post(f"/tickets/{me}/ask").json()["cached"]  # free, so still served
    stopped = client.post(f"/tickets/{me}/ask", params={"fresh": "true"})
    assert stopped.status_code == 429
    assert "budget" in stopped.json()["detail"]
    assert len(llm.prompts) == 1


def test_feedback_is_saved_and_shows_up_in_admin_stats(ask) -> None:
    client, numbers, _ = ask
    me = numbers["VPN disconnects on my home network"]
    answer = client.post(f"/tickets/{me}/ask").json()

    res = client.post(
        f"/suggestions/{answer['id']}/feedback", json={"rating": "up", "fixed_it": True}
    )
    assert res.status_code == 200, res.text
    assert res.json()["feedback"] | {"at": None} == {
        "rating": "up",
        "fixed_it": True,
        "by": "demo.engineer",
        "at": None,
    }
    # A cached answer carries the latest feedback too (it's read from MongoDB).
    assert client.post(f"/tickets/{me}/ask").json()["feedback"]["rating"] == "up"
    missing = client.post("/suggestions/" + "f" * 32 + "/feedback", json={"rating": "down"})
    assert missing.status_code == 404

    stats = client.get("/admin/stats", headers=auth_headers(client, "admin")).json()
    assert stats["feedback"]["up"] >= 1 and stats["feedback"]["fixed_it"] >= 1
    assert stats["feedback"]["helpful_rate"] is not None
    cited = {c["number"] for c in stats["most_cited"]}
    assert answer["answer"]["steps"][0]["citations"][0] in cited
    assert stats["per_day"][-1]["answers"] >= 1
    assert stats["budget"]["spent_today_usd"] > 0
    assert stats["cache"]["answer:hit"] >= 1
