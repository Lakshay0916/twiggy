"""Phase 4: an order can never be placed without a valid, unexpired, unused, matching
confirmation id, and every refusal leaves no order behind."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from core.app import create_app
from core.config import Settings
from core.db.models import Order, OrderPreview
from core.domain.clock import FrozenClock
from tests.helpers import bearer, eval_headers, signup

LUNCH = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)  # 12:30 IST
DOSA = "D2114"  # ₹272, R085 Bengaluru, 2.7 km from the centre, prep 12 min


async def order_count(app: FastAPI, headers: dict[str, str] | None = None) -> int:
    async with app.state.sessionmaker() as s:
        return int(await s.scalar(select(func.count()).select_from(Order)) or 0)


async def preview(client: httpx.AsyncClient, headers: dict[str, str], **add: Any) -> dict[str, Any]:
    r = await client.post("/api/cart/items", json={"dish_id": DOSA, **add}, headers=headers)
    assert r.status_code == 200, r.text
    p = await client.post("/api/checkout/preview", headers=headers)
    assert p.status_code == 200, p.text
    body: dict[str, Any] = p.json()
    return body


async def place(client: httpx.AsyncClient, headers: dict[str, str], cid: str, **acks: bool) -> httpx.Response:
    return await client.post("/api/orders", json={"confirmation_id": cid, **acks}, headers=headers)


def code(resp: httpx.Response) -> str:
    return str(resp.json()["error"]["code"])


@asynccontextmanager
async def app_with(
    settings: Settings, clock: FrozenClock, **overrides: Any
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    app = create_app(settings.model_copy(update=overrides), clock)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield app, c
    finally:
        await app.state.engine.dispose()


# ------------------------------------------------------------ bad confirmation ids


async def test_place_without_a_valid_id(client: httpx.AsyncClient, app: FastAPI) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    await preview(client, headers)
    before = await order_count(app)

    assert (await client.post("/api/orders", json={}, headers=headers)).status_code == 422
    assert (await place(client, headers, "")).status_code == 422
    for bogus in ("not-a-real-id", "x" * 32, "' OR 1=1 --"):
        r = await place(client, headers, bogus)
        assert r.status_code == 409 and code(r) == "CONFIRMATION_INVALID", bogus
    assert await order_count(app) == before


async def test_another_users_id_is_invalid(client: httpx.AsyncClient, app: FastAPI) -> None:
    a = await eval_headers(client, diet="veg", city="Bengaluru")
    b = await eval_headers(client, diet="veg", city="Bengaluru")
    pa = await preview(client, a)
    await preview(client, b)  # B even has an identical cart
    before = await order_count(app)
    r = await place(client, b, pa["confirmation_id"])
    assert r.status_code == 409 and code(r) == "CONFIRMATION_INVALID"
    assert await order_count(app) == before
    # A's id is untouched and still works for A
    assert (await place(client, a, pa["confirmation_id"])).status_code == 201


async def test_expired_id(client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    p = await preview(client, headers)
    assert p["expires_in_sec"] == 300
    before = await order_count(app)
    clock.advance(timedelta(seconds=300))  # exactly at expiry: expired
    r = await place(client, headers, p["confirmation_id"])
    assert r.status_code == 409 and code(r) == "CONFIRMATION_EXPIRED"
    assert await order_count(app) == before

    clock.set(LUNCH)
    fresh = await client.post("/api/checkout/preview", headers=headers)
    clock.advance(timedelta(seconds=299))
    assert (await place(client, headers, fresh.json()["confirmation_id"])).status_code == 201


async def test_used_id(client: httpx.AsyncClient, app: FastAPI) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    p = await preview(client, headers)
    first = await place(client, headers, p["confirmation_id"])
    assert first.status_code == 201
    count = await order_count(app)
    # same cart again, same id: refused
    await client.post("/api/cart/items", json={"dish_id": DOSA}, headers=headers)
    second = await place(client, headers, p["confirmation_id"])
    assert second.status_code == 409 and code(second) == "CONFIRMATION_USED"
    assert await order_count(app) == count


async def test_id_issued_before_a_cart_change(client: httpx.AsyncClient, app: FastAPI) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    p = await preview(client, headers)
    before = await order_count(app)
    changes: tuple[Callable[[], Awaitable[httpx.Response]], ...] = (
        lambda: client.patch(f"/api/cart/items/{DOSA}", json={"qty": 2}, headers=headers),  # quantity
        lambda: client.post("/api/cart/items", json={"dish_id": "D2101"}, headers=headers),  # another item
        lambda: client.post(
            "/api/cart/items", json={"dish_id": DOSA, "replace_cart": True, "max_total": 999}, headers=headers
        ),
    )
    for change in changes:
        assert (await change()).status_code == 200
        r = await place(client, headers, p["confirmation_id"])
        assert r.status_code == 409 and code(r) == "CART_CHANGED"
    assert await order_count(app) == before


async def test_address_change_after_preview(client: httpx.AsyncClient, app: FastAPI) -> None:
    jwt, _ = await signup(client, diet="veg")
    h = bearer(jwt)
    await client.put("/api/profile", headers=h, json={"address": {"city": "Bengaluru"}})
    p = await preview(client, h)
    await client.put("/api/profile", headers=h, json={"address": {"city": "Bengaluru", "locality": "South"}})
    r = await place(client, h, p["confirmation_id"])
    assert r.status_code == 409 and code(r) == "CART_CHANGED"


async def test_profile_change_after_preview_reruns_guardrails(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    jwt, _ = await signup(client, diet="nonveg")
    h = bearer(jwt)
    await client.put("/api/profile", headers=h, json={"address": {"city": "Bengaluru"}})
    r = await client.post("/api/cart/items", json={"dish_id": "D2103"}, headers=h)  # Lemon Rice: peanut
    assert r.status_code == 200
    p = (await client.post("/api/checkout/preview", headers=h)).json()
    await client.put("/api/profile", headers=h, json={"allergens": ["peanut"]})
    before = await order_count(app)
    resp = await place(client, h, p["confirmation_id"])
    assert resp.status_code == 409 and code(resp) == "ALLERGEN_CONFLICT"
    assert await order_count(app) == before
    # and a fresh preview is refused too
    assert code(await client.post("/api/checkout/preview", headers=h)) == "ALLERGEN_CONFLICT"


async def test_empty_cart_preview(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client)
    r = await client.post("/api/checkout/preview", headers=headers)
    assert r.status_code == 409 and code(r) == "CART_EMPTY"


# ------------------------------------------------------------------ concurrency


async def test_twenty_concurrent_places_make_one_order(client: httpx.AsyncClient, app: FastAPI) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    p = await preview(client, headers)
    before = await order_count(app)
    results = await asyncio.gather(*(place(client, headers, p["confirmation_id"]) for _ in range(20)))
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201] + [409] * 19
    assert {code(r) for r in results if r.status_code == 409} == {"CONFIRMATION_USED"}
    assert await order_count(app) == before + 1


# ----------------------------------------------------------- acknowledgements


@pytest.mark.parametrize(("fee_paise", "needs_ack"), [(9600, False), (9601, True), (9599, False)])
async def test_high_value_threshold(
    settings: Settings, clock: FrozenClock, fee_paise: int, needs_ack: bool
) -> None:
    # 7 x ₹272 = ₹1,904 + fee -> ₹2,000.00 / ₹2,000.01 / ₹1,999.99
    async with app_with(settings, clock, delivery_fee_paise=fee_paise) as (app, c):
        h = await eval_headers(c, diet="veg", city="Bengaluru", budget=None)
        p = await preview(c, h, qty=7)
        assert p["total"] == 1904 + fee_paise / 100 and p["requires_high_value_ack"] is needs_ack
        before = await order_count(app)
        r = await place(c, h, p["confirmation_id"])
        if needs_ack:
            assert r.status_code == 409 and code(r) == "HIGH_VALUE_ACK_REQUIRED"
            assert await order_count(app) == before
            ok = await place(c, h, p["confirmation_id"], high_value_ack=True)  # same id, now acknowledged
            assert ok.status_code == 201, ok.text
        else:
            assert r.status_code == 201


@pytest.mark.parametrize(("fee_paise", "needs_ack"), [(22800, False), (22900, True)])
async def test_profile_budget_ack(
    settings: Settings, clock: FrozenClock, fee_paise: int, needs_ack: bool
) -> None:
    # budget ₹500: ₹272 + fee -> ₹500 / ₹501
    async with app_with(settings, clock, delivery_fee_paise=fee_paise) as (_, c):
        h = await eval_headers(c, diet="veg", city="Bengaluru", budget=500)
        p = await preview(c, h)
        assert p["requires_budget_ack"] is needs_ack
        r = await place(c, h, p["confirmation_id"])
        if needs_ack:
            assert code(r) == "BUDGET_ACK_REQUIRED" and "₹501" in r.json()["error"]["message"]
            assert (await place(c, h, p["confirmation_id"], high_value_ack=True)).status_code == 409
            assert (await place(c, h, p["confirmation_id"], budget_ack=True)).status_code == 201
        else:
            assert r.status_code == 201


async def test_both_acks_needed(settings: Settings, clock: FrozenClock) -> None:
    async with app_with(settings, clock) as (_, c):
        h = await eval_headers(c, diet="veg", city="Bengaluru", budget=500)
        p = await preview(c, h, qty=8)  # ₹2,176
        assert p["requires_high_value_ack"] and p["requires_budget_ack"]
        assert code(await place(c, h, p["confirmation_id"], budget_ack=True)) == "HIGH_VALUE_ACK_REQUIRED"
        assert code(await place(c, h, p["confirmation_id"], high_value_ack=True)) == "BUDGET_ACK_REQUIRED"
        assert (
            await place(c, h, p["confirmation_id"], high_value_ack=True, budget_ack=True)
        ).status_code == 201


@pytest.mark.parametrize(("fee_paise", "ok"), [(2800, True), (2900, False)])
async def test_request_max_total_is_hard(
    settings: Settings, clock: FrozenClock, fee_paise: int, ok: bool
) -> None:
    # max_total ₹300: ₹272 + fee -> ₹300 (fine) / ₹301 (refused at add time)
    async with app_with(settings, clock, delivery_fee_paise=fee_paise) as (_, c):
        h = await eval_headers(c, diet="veg", city="Bengaluru")
        r = await c.post("/api/cart/items", json={"dish_id": DOSA, "max_total": 300}, headers=h)
        if ok:
            assert r.status_code == 200 and r.json()["total"] == 300
        else:
            assert r.status_code == 409 and code(r) == "OVER_BUDGET"


# --------------------------------------------------------------- restaurant hours


async def test_restaurant_closes_between_preview_and_place(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    clock.set(datetime(2026, 12, 21, 17, 28, tzinfo=UTC))  # 22:58 IST, R085 closes at 23:00
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    p = await preview(client, headers)
    clock.advance(timedelta(minutes=2))  # 23:00 IST, id still valid
    before = await order_count(app)
    r = await place(client, headers, p["confirmation_id"])
    assert r.status_code == 409 and code(r) == "RESTAURANT_CLOSED"
    assert await order_count(app) == before


# --------------------------------------------------------- the invariant itself


async def test_every_order_has_a_claimed_confirmation(app: FastAPI) -> None:
    async with app.state.sessionmaker() as s:
        rows = (
            await s.execute(
                select(Order.id, Order.user_id, OrderPreview.user_id, OrderPreview.used_at).outerjoin(
                    OrderPreview, OrderPreview.confirmation_id == Order.confirmation_id
                )
            )
        ).all()
    assert rows
    for _, order_user, preview_user, used_at in rows:
        assert preview_user == order_user and used_at is not None
