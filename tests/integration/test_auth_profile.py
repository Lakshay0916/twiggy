"""M1: signup/login/profile, MCP tokens, eval tokens and per-user isolation."""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from core.config import Settings
from core.domain.clock import FrozenClock

CENTROIDS = {"Bengaluru": (12.96801, 77.5871), "Mumbai": (19.05897, 72.87822), "Delhi": (28.62248, 77.21457)}


def _email() -> str:
    return f"user-{uuid.uuid4().hex[:10]}@example.com"


async def signup(client: httpx.AsyncClient, **extra: Any) -> tuple[str, dict[str, Any]]:
    resp = await client.post(
        "/api/auth/signup", json={"email": _email(), "password": "hunter2hunter2", **extra}
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    client.cookies.clear()  # tests authenticate explicitly with bearer tokens
    return body["access_token"], body["profile"]


async def eval_token(client: httpx.AsyncClient, **body: Any) -> str:
    payload = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500, **body}
    resp = await client.post("/api/eval/token", json=payload)
    assert resp.status_code == 201, resp.text
    assert set(resp.json()) == {"token"}
    return str(resp.json()["token"])


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ----------------------------------------------------------------- signup/login


async def test_signup_login_profile_update(client: httpx.AsyncClient) -> None:
    email = _email()
    resp = await client.post("/api/auth/signup", json={"email": email, "password": "hunter2hunter2"})
    assert resp.status_code == 201
    assert "twiggy_session" in resp.cookies and resp.json()["profile"]["diet"] == "nonveg"

    # the httpOnly cookie alone authenticates the web app
    assert (await client.get("/api/profile")).json()["email"] == email
    client.cookies.clear()

    login = await client.post("/api/auth/login", json={"email": email.upper(), "password": "hunter2hunter2"})
    assert login.status_code == 200
    jwt = login.json()["access_token"]
    client.cookies.clear()

    upd = await client.put(
        "/api/profile",
        headers=bearer(jwt),
        json={
            "diet": "Jain",
            "allergens": ["groundnut", "Milk"],
            "default_budget": 450,
            "address": {"city": "bangalore", "locality": "north", "line": "12 MG Road"},
        },
    )
    assert upd.status_code == 200, upd.text
    p = upd.json()
    assert p["diet"] == "jain" and p["allergens"] == ["dairy", "peanut"] and p["default_budget"] == 450
    assert p["address"]["city"] == "Bengaluru" and p["address"]["locality"] == "North"
    assert p["address"]["line"] == "12 MG Road"

    # change the address again: still exactly one default address
    again = await client.put("/api/profile", headers=bearer(jwt), json={"address": {"city": "Bengaluru"}})
    assert again.json()["address"]["locality"] == "Central"
    assert (await client.get("/api/profile", headers=bearer(jwt))).json()["address"]["locality"] == "Central"

    cleared = await client.put("/api/profile", headers=bearer(jwt), json={"clear_budget": True})
    assert cleared.json()["default_budget"] is None


async def test_signup_validation_and_duplicates(client: httpx.AsyncClient) -> None:
    email = _email()
    assert (
        await client.post("/api/auth/signup", json={"email": email, "password": "short"})
    ).status_code == 422
    assert (
        await client.post("/api/auth/signup", json={"email": "nope", "password": "longenough1"})
    ).status_code == 422
    ok = await client.post("/api/auth/signup", json={"email": email, "password": "longenough1"})
    assert ok.status_code == 201
    dup = await client.post("/api/auth/signup", json={"email": email.upper(), "password": "longenough1"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "CONFLICT"


async def test_login_rejects_bad_password(client: httpx.AsyncClient) -> None:
    email = _email()
    await client.post("/api/auth/signup", json={"email": email, "password": "longenough1"})
    client.cookies.clear()
    resp = await client.post("/api/auth/login", json={"email": email, "password": "wrong-password"})
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "UNAUTHORIZED"


async def test_profile_address_validation(client: httpx.AsyncClient) -> None:
    jwt, _ = await signup(client)
    cases = [
        {"city": "Kolkata"},
        {"city": "Mumbai", "locality": "Atlantis"},
        {"city": "Mumbai", "lat": 12.97, "lng": 77.59},  # a Bengaluru pin for a Mumbai address
        {"city": "Mumbai", "lat": 19.07},
    ]
    for address in cases:
        resp = await client.put("/api/profile", headers=bearer(jwt), json={"address": address})
        assert resp.status_code == 422, address
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
    pinned = await client.put(
        "/api/profile", headers=bearer(jwt), json={"address": {"city": "Mumbai", "lat": 19.07, "lng": 72.88}}
    )
    assert pinned.status_code == 200 and pinned.json()["address"]["lat"] == 19.07
    bad = await client.put("/api/profile", headers=bearer(jwt), json={"diet": "vegan"})
    assert bad.status_code == 422


async def test_localities(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/localities", params={"city": "pune"})
    names = [loc["name"] for loc in resp.json()]
    assert names == ["Central", "North", "South", "East", "West"]
    assert (await client.get("/api/localities", params={"city": "Goa"})).status_code == 422
    assert len((await client.get("/api/cities")).json()) == 6


# --------------------------------------------------------------------- auth


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer twg_nope"},
        {"Authorization": "Bearer a.b.c"},
        {"Authorization": "Basic abc"},
    ],
)
async def test_protected_routes_need_valid_credentials(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.get("/api/profile", headers=headers)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHORIZED"


async def test_api_token_create_use_revoke(client: httpx.AsyncClient) -> None:
    jwt, _ = await signup(client)
    created = await client.post("/api/tokens", headers=bearer(jwt), json={"name": "cursor"})
    assert created.status_code == 201
    raw, token_id = created.json()["token"], created.json()["id"]
    assert raw.startswith("twg_")

    assert (await client.get("/api/profile", headers=bearer(raw))).status_code == 200
    listed = (await client.get("/api/tokens", headers=bearer(jwt))).json()
    assert [t["name"] for t in listed] == ["cursor"] and "token" not in listed[0]

    assert (await client.delete(f"/api/tokens/{token_id}", headers=bearer(jwt))).status_code == 204
    revoked = await client.get("/api/profile", headers=bearer(raw))
    assert revoked.status_code == 401


async def test_user_a_cannot_touch_user_b(client: httpx.AsyncClient) -> None:
    jwt_a, prof_a = await signup(client, diet="veg", allergens=["peanut"])
    jwt_b, prof_b = await signup(client, diet="nonveg")
    tok_b = (await client.post("/api/tokens", headers=bearer(jwt_b), json={})).json()

    # each credential only ever sees its own profile
    assert (await client.get("/api/profile", headers=bearer(jwt_a))).json()["email"] == prof_a["email"]
    assert (await client.get("/api/profile", headers=bearer(tok_b["token"]))).json()["email"] == prof_b[
        "email"
    ]

    # A can't list or revoke B's token: it looks like it doesn't exist (404, not 403)
    assert (await client.get("/api/tokens", headers=bearer(jwt_a))).json() == []
    resp = await client.delete(f"/api/tokens/{tok_b['id']}", headers=bearer(jwt_a))
    assert resp.status_code == 404
    assert (await client.get("/api/profile", headers=bearer(tok_b["token"]))).status_code == 200

    # A user id in the request is never honoured
    resp = await client.put("/api/profile", headers=bearer(jwt_a), json={"user_id": "x", "diet": "nonveg"})
    assert resp.status_code == 422


# ----------------------------------------------------------------- eval token


async def test_eval_token_contract(client: httpx.AsyncClient) -> None:
    token = await eval_token(client, diet="jain", allergens=["peanut"], city="Bengaluru", budget=500)
    p = (await client.get("/api/profile", headers=bearer(token))).json()
    assert p["diet"] == "jain" and p["allergens"] == ["peanut"] and p["default_budget"] == 500
    assert p["is_eval"] is True
    lat, lng = CENTROIDS["Bengaluru"]
    assert p["address"]["city"] == "Bengaluru"
    assert abs(p["address"]["lat"] - lat) < 1e-4 and abs(p["address"]["lng"] - lng) < 1e-4


async def test_eval_tokens_are_fresh_users(client: httpx.AsyncClient) -> None:
    t1 = await eval_token(client, city="Mumbai")
    t2 = await eval_token(client, city="Mumbai")
    e1 = (await client.get("/api/profile", headers=bearer(t1))).json()["email"]
    e2 = (await client.get("/api/profile", headers=bearer(t2))).json()["email"]
    assert t1 != t2 and e1 != e2


async def test_eval_token_normalises_and_validates(client: httpx.AsyncClient) -> None:
    token = await eval_token(client, diet="eggetarian", allergens=["Groundnut", "nuts", "Milk"], city="delhi")
    p = (await client.get("/api/profile", headers=bearer(token))).json()
    assert p["diet"] == "eggetarian" and p["allergens"] == ["dairy", "peanut", "tree_nut"]
    assert p["address"]["city"] == "Delhi"

    no_budget = await eval_token(client, budget=None)
    assert (await client.get("/api/profile", headers=bearer(no_budget))).json()["default_budget"] is None

    for bad in (
        {"diet": "vegan", "city": "Pune"},
        {"diet": "veg", "city": "Kolkata"},
        {"diet": "veg", "city": "Pune", "budget": -5},
        {"diet": "veg", "city": "Pune", "allergens": "peanut"},
        {"city": "Pune"},
    ):
        resp = await client.post("/api/eval/token", json=bad)
        assert resp.status_code == 422, bad
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_eval_token_expires_after_ttl(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    token = await eval_token(client)
    clock.advance(timedelta(days=6, hours=23))
    assert (await client.get("/api/profile", headers=bearer(token))).status_code == 200
    clock.advance(timedelta(hours=2))
    assert (await client.get("/api/profile", headers=bearer(token))).status_code == 401


async def test_eval_user_cannot_log_in_with_password(client: httpx.AsyncClient) -> None:
    token = await eval_token(client)
    email = (await client.get("/api/profile", headers=bearer(token))).json()["email"]
    resp = await client.post("/api/auth/login", json={"email": email, "password": "anything"})
    assert resp.status_code in (401, 422)


async def test_eval_token_rate_limit_and_disable(settings: Settings, clock: FrozenClock) -> None:
    from core.app import create_app

    async def run(app: FastAPI, n: int) -> list[int]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            body = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 300}
            return [(await c.post("/api/eval/token", json=body)).status_code for _ in range(n)]

    limited = create_app(settings.model_copy(update={"eval_token_rate_per_hour": 3}), clock)
    assert await run(limited, 4) == [201, 201, 201, 429]
    await limited.state.engine.dispose()

    disabled = create_app(settings.model_copy(update={"eval_token_enabled": False}), clock)
    assert await run(disabled, 1) == [404]
    await disabled.state.engine.dispose()
