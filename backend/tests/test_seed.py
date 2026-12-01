"""Tests for the synthetic data: generator, paraphrase pass and MongoDB loader."""

import asyncio
import json
import re
from datetime import timedelta

import pytest

from app.ai.llm import FakeLLM
from app.models.ticket import LabeledTicket, Ticket
from seed.generate import AUTO_CLOSE_DAYS, Generator, load_catalogue, split_templates, write_jsonl
from seed.load import load
from seed.paraphrase import apply_rewrite, paraphrase_all

CATALOGUE = load_catalogue()
ROOT_CAUSES = {f"{a['id']}/{c['id']}" for a in CATALOGUE for c in a["causes"]}


@pytest.fixture(scope="module")
def corpus():
    return Generator(seed=7).corpus(600)


def as_json(rows):
    return json.dumps(rows, default=str, sort_keys=True)


# ---- catalogue ------------------------------------------------------------------------------


def test_catalogue_shape():
    ids = [a["id"] for a in CATALOGUE]
    assert len(ids) == 40
    assert len(set(ids)) == len(ids)
    for a in CATALOGUE:
        assert 2 <= len(a["causes"]) <= 4
        assert len({c["id"] for c in a["causes"]}) == len(a["causes"])
        assert a["vague"] and a["checks"]
        for c in a["causes"]:
            assert c["found"] and c["fix"] and c["summary"]


# ---- generator ------------------------------------------------------------------------------


def test_generator_is_deterministic():
    assert as_json(Generator(seed=1).corpus(100)) == as_json(Generator(seed=1).corpus(100))
    assert as_json(Generator(seed=1).corpus(100)) != as_json(Generator(seed=2).corpus(100))


def test_every_ticket_is_valid(corpus):
    assert len(corpus) == 600
    for t in corpus:
        labeled = LabeledTicket(**t, number="INC0010001")
        assert labeled.labels.root_cause_id in ROOT_CAUSES
        assert labeled.source == "synthetic"
        assert labeled.resolution_notes and labeled.resolved_by
        assert 2 <= len(labeled.work_notes) <= 5
        assert not re.search(r"\{\w+\}", as_json(t)), "unfilled placeholder"


def test_ticket_history_is_in_order(corpus):
    gen = Generator(seed=7)
    for t in corpus:
        times = [t["created_at"], *(n["created_at"] for n in t["work_notes"]), t["resolved_at"]]
        assert times == sorted(times)
        assert t["created_at"] >= gen.end - timedelta(days=550)
        closed = t["resolved_at"] < gen.end - timedelta(days=AUTO_CLOSE_DAYS)
        assert t["status"] == ("closed" if closed else "resolved")
    assert [t["created_at"] for t in corpus] == sorted(t["created_at"] for t in corpus)


def test_data_is_messy_on_purpose(corpus):
    vague = sum(t["labels"]["vague"] for t in corpus)
    assert 0.05 < vague / len(corpus) < 0.15
    groups = [t["labels"]["duplicate_group"] for t in corpus if t["labels"]["duplicate_group"]]
    assert any(groups.count(g) >= 2 for g in groups), "some incidents are reported twice"
    lazy = [t for t in corpus if len(t["resolution_notes"]) < 40]
    assert lazy, "some tickets should only explain the cause in the work notes"


def test_queries_use_held_out_wording():
    queries = Generator(seed=8).queries(200)
    corpus_sentences = set()
    for a in CATALOGUE:
        corpus_sentences.update(split_templates(a, held_out=False)[1])
    for q in queries:
        assert q["expected"]["root_cause_id"] in ROOT_CAUSES
        assert "labels" not in q and "work_notes" not in q
        for sentence in corpus_sentences:
            if "{" not in sentence:
                assert sentence.lower().rstrip(".") not in q["description"].lower()


# ---- paraphrase (pass 2) --------------------------------------------------------------------


def test_paraphrase_rewrites_text_and_keeps_labels(corpus):
    ticket = corpus[0]

    def reply(prompt: str) -> str:
        original = json.loads(prompt[prompt.index("{") :])
        return json.dumps(
            {
                "short_description": "rewritten short",
                "description": "rewritten description",
                "work_notes": [f"note {i}" for i, _ in enumerate(original["work_notes"])],
            }
        )

    llm = FakeLLM(reply)
    [out], failures = asyncio.run(paraphrase_all([ticket], llm))
    assert failures == 0
    assert out["description"] == "rewritten description"
    assert out["work_notes"][0]["body"] == "note 0"
    assert out["work_notes"][0]["created_at"] == ticket["work_notes"][0]["created_at"]
    assert out["labels"] == ticket["labels"]
    assert out["resolution_notes"] == ticket["resolution_notes"]


def test_paraphrase_keeps_original_when_reply_is_bad(corpus):
    llm = FakeLLM(lambda prompt: "not json")
    [out], failures = asyncio.run(paraphrase_all([corpus[0]], llm))
    assert failures == 1
    assert out == corpus[0]
    with pytest.raises(ValueError):
        apply_rewrite(corpus[0], json.dumps({"short_description": "ok ok", "description": "x"}))


# ---- loading into MongoDB (needs MongoDB, like the ticket API tests) -------------------------


def test_load_assigns_numbers_and_hides_labels(client, new_ticket, tmp_path):
    first = new_ticket()  # INC0010001, opened in the app
    path = tmp_path / "tickets.jsonl"
    write_jsonl(Generator(seed=3).corpus(30), path)

    assert asyncio.run(load(path, replace=False, batch_size=12)) == 30

    res = client.get("/tickets", params={"limit": 100})
    body = res.json()
    assert body["total"] == 31
    numbers = sorted(t["number"] for t in body["items"])
    assert numbers == [f"INC{10001 + i:07d}" for i in range(31)]
    assert all("labels" not in t for t in body["items"])

    seeded = client.get(f"/tickets/{numbers[-1]}").json()
    assert seeded["source"] == "synthetic" and "labels" not in seeded
    assert seeded["status"] in ("resolved", "closed")
    Ticket(**seeded)

    # A ticket opened after seeding gets the next free number.
    assert new_ticket()["number"] == "INC0010032"
    assert client.get(f"/tickets/{first['number']}").json()["source"] == "portal"


def test_load_replace_only_removes_synthetic_tickets(client, new_ticket, tmp_path):
    new_ticket()
    path = tmp_path / "tickets.jsonl"
    write_jsonl(Generator(seed=4).corpus(10), path)

    asyncio.run(load(path, replace=False))
    asyncio.run(load(path, replace=True))  # running the seed twice must not double the data

    assert client.get("/tickets").json()["total"] == 11
