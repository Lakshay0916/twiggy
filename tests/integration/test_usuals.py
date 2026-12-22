"""Usuals from real delivered orders, over REST and MCP: what is suggested, and what never is."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from core.db.models import Dish, User
from core.domain.clock import FrozenClock
from core.domain.errors import DomainError
from core.seed.history import parse_basket, seed_history
from tests.conftest import LiveServer
from tests.helpers import eval_headers

LUNCH = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)  # 12:30 IST
# Sweet Corner 85 (R085, Bengaluru, open 10:00-23:00): no peanut in either dish
DOSA, UPMA = "D2114", "D2115"  # Mysore Masala Dosa (no allergens), Rava Upma (gluten, tree nut)


async def deliver(
    client: httpx.AsyncClient,
    app: FastAPI,
    clock: FrozenClock,
    h: dict[str, str],
    items: dict[str, int],
    at: datetime,
) -> None:
    """Order ``items`` at ``at`` through the public API and let the simulator deliver it."""
    clock.set(at)
    assert (await client.delete("/api/cart", headers=h)).status_code == 200
    for dish, qty in items.items():
        r = await client.post("/api/cart/items", json={"dish_id": dish, "qty": qty}, headers=h)
        assert r.status_code == 200, r.text
    cid = (await client.post("/api/checkout/preview", headers=h)).json()["confirmation_id"]
    r = await client.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    assert r.status_code == 201, r.text
    clock.set(at + timedelta(hours=2))
    await app.state.simulator.tick()
    assert (await client.get(f"/api/orders/{r.json()['order_id']}", headers=h)).json()[
        "status"
    ] == "DELIVERED"


async def regular(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock, **profile: Any
) -> dict[str, str]:
    """A Bengaluru user who had dosa + upma delivered twice (2 and 1 days ago)."""
    h = await eval_headers(client, allergens=["peanut"], budget=2000, **profile)
    await deliver(client, app, clock, h, {DOSA: 1, UPMA: 1}, LUNCH - timedelta(days=2))
    await deliver(client, app, clock, h, {DOSA: 2, UPMA: 1}, LUNCH - timedelta(days=1))
    clock.set(LUNCH)
    return h


async def usuals(client: httpx.AsyncClient, h: dict[str, str]) -> dict[str, Any]:
    r = await client.get("/api/usuals", headers=h)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


@contextlib.asynccontextmanager
async def dish_changed(app: FastAPI, dish_id: str, **values: Any) -> AsyncIterator[None]:
    """Change a catalogue row for one test (a menu update), and put it back afterwards."""
    async with app.state.sessionmaker() as s:
        before = await s.get(Dish, dish_id)
        assert before is not None
        old = {k: getattr(before, k) for k in values}
        await s.execute(update(Dish).where(Dish.id == dish_id).values(**values))
        await s.commit()
    try:
        yield
    finally:
        async with app.state.sessionmaker() as s:
            await s.execute(update(Dish).where(Dish.id == dish_id).values(**old))
            await s.commit()


async def test_two_deliveries_of_the_same_dishes_make_a_usual(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    h = await regular(client, app, clock)
    body = await usuals(client, h)
    [u] = body["usuals"]
    assert u["restaurant_id"] == "R085" and u["times_ordered"] == 2
    assert {(i["dish_id"], i["qty"]) for i in u["items"]} == {(DOSA, 2), (UPMA, 1)}  # the latest quantities
    assert u["eta_min"] and u["total_display"].startswith("₹")
    assert body["skipped"] == []


async def test_one_order_or_an_undelivered_one_is_not_a_usual(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    h = await eval_headers(client, allergens=[], budget=2000)
    await deliver(client, app, clock, h, {DOSA: 1}, LUNCH - timedelta(days=1))
    clock.set(LUNCH)
    assert (await client.post("/api/cart/items", json={"dish_id": DOSA}, headers=h)).status_code == 200
    cid = (await client.post("/api/checkout/preview", headers=h)).json()["confirmation_id"]
    assert (await client.post("/api/orders", json={"confirmation_id": cid}, headers=h)).status_code == 201
    assert (await usuals(client, h))["usuals"] == []  # one delivered + one still on its way


async def test_a_closed_restaurant_is_not_suggested(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    h = await regular(client, app, clock)
    clock.set(datetime(2026, 12, 21, 22, 30, tzinfo=UTC))  # 04:00 IST: R085 opens at 10:00
    body = await usuals(client, h)
    assert body["usuals"] == []
    [s] = body["skipped"]
    assert s["code"] == "RESTAURANT_CLOSED" and "opens at 10:00" in s["reason"]


async def test_an_allergen_added_to_the_profile_rules_the_usual_out(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    h = await regular(client, app, clock)
    r = await client.put("/api/profile", json={"allergens": ["peanut", "gluten"]}, headers=h)
    assert r.status_code == 200, r.text
    body = await usuals(client, h)
    assert body["usuals"] == []
    assert body["skipped"][0]["code"] == "ALLERGEN_CONFLICT" and "gluten" in body["skipped"][0]["reason"]


async def test_an_allergen_newly_added_to_a_dish_rules_the_usual_out(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    """The order's snapshot said the dosa had no allergens; the catalogue now says peanut."""
    h = await regular(client, app, clock)
    async with dish_changed(app, DOSA, allergens=["peanut"]):
        body = await usuals(client, h)
        assert body["usuals"] == []
        assert body["skipped"][0]["code"] == "ALLERGEN_CONFLICT" and "peanut" in body["skipped"][0]["reason"]
    assert len((await usuals(client, h))["usuals"]) == 1  # back on the menu as it was


async def test_a_dish_taken_off_the_menu_rules_the_usual_out(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    h = await regular(client, app, clock)
    async with dish_changed(app, UPMA, available=False):
        body = await usuals(client, h)
        assert body["usuals"] == []
        assert body["skipped"][0]["code"] == "NOT_FOUND" and "Rava Upma" in body["skipped"][0]["reason"]


async def test_usuals_are_per_user(client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock) -> None:
    await regular(client, app, clock)
    stranger = await eval_headers(client, allergens=[], budget=2000)
    body = await usuals(client, stranger)
    assert body["usuals"] == [] and body["skipped"] == []
    assert (await client.get("/api/usuals")).status_code == 401


async def test_get_usuals_over_mcp_returns_the_same_usual(live: LiveServer) -> None:
    """The MCP tool is the same domain call, for the token's user (it takes no arguments)."""
    from tests.mcp_client import eval_token as live_token
    from tests.mcp_client import mcp_session

    token = await live_token(live.base_url, diet="veg", allergens=["peanut"], city="Bengaluru", budget=2000)
    h = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=live.base_url) as c:
        await deliver(c, live.app, live.clock, h, {DOSA: 1, UPMA: 1}, LUNCH - timedelta(days=2))
        await deliver(c, live.app, live.clock, h, {DOSA: 1, UPMA: 1}, LUNCH - timedelta(days=1))
    live.clock.set(LUNCH)
    async with mcp_session(live.mcp_url, token) as m:
        data = (await m.call("get_usuals")).data
    assert [u["restaurant_name"] for u in data["usuals"]] == ["Sweet Corner 85"]
    assert data["usuals"][0]["times_ordered"] == 2 and data["skipped"] == []


async def test_seeded_history_goes_through_the_real_order_path(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    """``core.seed.history`` (demo and eval setup) makes real, delivered, guardrail-checked orders."""
    h = await eval_headers(client, allergens=["peanut"], budget=2000)
    email = (await client.get("/api/profile", headers=h)).json()["email"]
    async with app.state.sessionmaker() as s:
        user_id = await s.scalar(select(User.id).where(User.email == email))
    assert user_id is not None
    ids = await seed_history(
        app.state.sessionmaker,
        user_id,
        [parse_basket("D2114:2,D2115")],
        now=LUNCH,
        settings=app.state.settings,
    )
    assert len(ids) == 2
    listed = (await client.get("/api/orders", headers=h)).json()
    assert {o["status"] for o in listed} == {"DELIVERED"} and len(listed) == 2
    [u] = (await usuals(client, h))["usuals"]
    assert {(i["dish_id"], i["qty"]) for i in u["items"]} == {(DOSA, 2), (UPMA, 1)}

    with pytest.raises(DomainError) as refused:  # history can't hold what the profile forbids
        await seed_history(
            app.state.sessionmaker, user_id, [parse_basket("D2116")], now=LUNCH, settings=app.state.settings
        )
    assert refused.value.code.value == "ALLERGEN_CONFLICT"  # Lemon Rice has peanut
    assert parse_basket(" d2114:2, D2115 ") == {"D2114": 2, "D2115": 1}
