"""Logins and roles: every role against every kind of route. Needs MongoDB and Redis."""

from datetime import UTC, datetime, timedelta

import pytest

from app.auth.tokens import TokenSigner
from app.config import get_settings
from app.main import app
from app.models.user import Role
from tests.conftest import auth_headers

# ------------------------------------------------------------------ tokens (no database)


def test_a_token_round_trips() -> None:
    signer = TokenSigner("secret", ttl_minutes=60)
    assert signer.read(signer.issue("alice", Role.ENGINEER)) == ("alice", Role.ENGINEER)


@pytest.mark.parametrize(
    "token",
    [
        # expired: issued 9 hours ago with an 8-hour lifetime
        TokenSigner("secret", 8 * 60).issue(
            "alice", Role.ADMIN, now=datetime.now(UTC) - timedelta(hours=9)
        ),
        # signed with another secret
        TokenSigner("other-secret", 60).issue("alice", Role.ADMIN),
        "not.a.token",
    ],
    ids=["expired", "wrong-secret", "garbage"],
)
def test_bad_tokens_are_rejected(token) -> None:
    from app.auth.tokens import TokenError

    with pytest.raises(TokenError):
        TokenSigner("secret", 60).read(token)


def test_a_tampered_token_is_rejected() -> None:
    import base64
    import json

    from app.auth.tokens import TokenError

    signer = TokenSigner("secret", 60)
    header, payload, signature = signer.issue("alice", Role.REQUESTER).split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["role"] = "admin"  # promote ourselves
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    with pytest.raises(TokenError):
        signer.read(f"{header}.{forged}.{signature}")


# ------------------------------------------------------------------ login API


def test_login_with_the_right_password(client) -> None:
    res = client.post(
        "/auth/login", json={"username": "demo.engineer", "password": "engineer-test-pw"}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["user"] == {**body["user"], "username": "demo.engineer", "role": "engineer"}
    assert body["expires_in"] == 8 * 3600
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.json()["username"] == "demo.engineer"
    assert "password_hash" not in me.json()


def test_wrong_password_and_unknown_user_look_the_same(client) -> None:
    wrong = client.post("/auth/login", json={"username": "demo.engineer", "password": "nope"})
    unknown = client.post("/auth/login", json={"username": "nobody", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_password_guessing_is_rate_limited(client) -> None:
    for _ in range(10):
        client.post("/auth/login", json={"username": "demo.admin", "password": "guess"})
    res = client.post("/auth/login", json={"username": "demo.admin", "password": "admin-test-pw"})
    assert res.status_code == 429
    assert int(res.headers["Retry-After"]) >= 1


def test_passwords_are_stored_hashed(client) -> None:
    from pymongo import MongoClient

    settings = get_settings()
    with MongoClient(settings.mongo_uri) as sync:
        user = sync[settings.mongo_db].users.find_one({"username": "demo.engineer"})
    assert user["password_hash"].startswith("$argon2id$")
    assert "engineer-test-pw" not in user["password_hash"]


def test_demo_login_can_be_turned_off(client, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "demo_login_enabled", False)
    assert client.post("/auth/demo/engineer").status_code == 404


def test_no_token_or_a_bad_one_is_401(client) -> None:
    client.headers.pop("Authorization")
    assert client.get("/tickets").status_code == 401
    expired = app.state.signer.issue(
        "demo.engineer", Role.ENGINEER, now=datetime.now(UTC) - timedelta(days=1)
    )
    res = client.get("/tickets", headers={"Authorization": f"Bearer {expired}"})
    assert res.status_code == 401 and res.json()["detail"] == "Login expired or invalid"
    assert client.get("/health").status_code == 200  # health checks stay public


# ------------------------------------------------------------------ who can do what


@pytest.fixture
def two_tickets(client, new_ticket):
    """One ticket opened by the demo requester, one by someone else."""
    requester = auth_headers(client, "requester")
    mine = client.post(
        "/tickets",
        json={
            "short_description": "Laptop will not boot",
            "description": "Black screen after the BIOS logo.",
            "caller": "someone.else",  # ignored: requesters open tickets for themselves
        },
        headers=requester,
    ).json()
    theirs = new_ticket(caller="colleague")
    return requester, mine, theirs


def test_requesters_only_see_their_own_tickets(client, two_tickets) -> None:
    requester, mine, theirs = two_tickets
    assert mine["caller"] == "demo.requester"

    listed = client.get("/tickets", headers=requester).json()
    assert [t["number"] for t in listed["items"]] == [mine["number"]] and listed["total"] == 1
    assert client.get(f"/tickets/{mine['number']}", headers=requester).status_code == 200
    # 404, not 403: don't confirm that someone else's ticket number exists.
    assert client.get(f"/tickets/{theirs['number']}", headers=requester).status_code == 404

    # Engineers see everything.
    assert client.get("/tickets").json()["total"] == 2


def test_requesters_cannot_work_tickets_or_use_ai(client, two_tickets) -> None:
    requester, mine, _ = two_tickets
    n = mine["number"]
    forbidden = [
        client.patch(f"/tickets/{n}", json={"priority": "1-critical"}, headers=requester),
        client.post(f"/tickets/{n}/work-notes", json={"body": "hi"}, headers=requester),
        client.post(
            f"/tickets/{n}/resolve",
            json={"resolution_notes": "Fixed it myself."},
            headers=requester,
        ),
        client.post(f"/tickets/{n}/ask", headers=requester),
        client.get(f"/tickets/{n}/suggestions", headers=requester),
        client.get(f"/tickets/{n}/similar", headers=requester),
        client.post("/search", json={"q": "laptop boot"}, headers=requester),
        client.post("/suggestions/" + "0" * 32 + "/feedback", json={}, headers=requester),
        client.get("/admin/stats", headers=requester),
    ]
    assert [r.status_code for r in forbidden] == [403] * len(forbidden)


def test_only_admins_see_stats(client) -> None:
    assert client.get("/admin/stats").status_code == 403  # the client is an engineer
    res = client.get("/admin/stats", headers=auth_headers(client, "admin"))
    assert res.status_code == 200, res.text
    assert res.json()["feedback"]["answers"] == 0


def test_every_response_has_a_request_id(client) -> None:
    res = client.get("/tickets", headers={"X-Request-ID": "abc123"})
    assert res.headers["X-Request-ID"] == "abc123"
    assert len(client.get("/health").headers["X-Request-ID"]) == 16
