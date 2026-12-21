"""Order lifecycle, tracking, cancellation and the SSE stream."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from core.domain import orders
from core.domain.clock import FrozenClock
from core.domain.errors import DomainError, ErrorCode
from core.simulator.lifecycle import order_updates
from tests.helpers import eval_headers

LUNCH = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)


async def placed_order(
    client: httpx.AsyncClient, headers: dict[str, str], dish: str = "D2114"
) -> dict[str, Any]:
    assert (await client.post("/api/cart/items", json={"dish_id": dish}, headers=headers)).status_code == 200
    cid = (await client.post("/api/checkout/preview", headers=headers)).json()["confirmation_id"]
    r = await client.post("/api/orders", json={"confirmation_id": cid}, headers=headers)
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def at(app: FastAPI, clock: FrozenClock, minutes: float) -> list[str]:
    clock.set(LUNCH + timedelta(minutes=minutes))
    return [c.status.value for c in await app.state.simulator.tick()]


# ----------------------------------------------------------------- unit-ish


def test_transition_table() -> None:
    S = orders.OrderStatus
    for current, target in [
        (S.PLACED, S.PREPARING),
        (S.DELIVERED, S.CANCELLED),
        (S.PREPARING, S.CANCELLED),
        (S.CANCELLED, S.PLACED),
    ]:
        with pytest.raises(DomainError) as e:
            orders.check_transition(current, target)
        assert e.value.code is ErrorCode.CONFLICT
    orders.check_transition(S.PLACED, S.ACCEPTED)
    assert orders.next_status(S.OUT_FOR_DELIVERY) is S.DELIVERED and orders.next_status(S.DELIVERED) is None


def test_schedule_matches_eta_and_speed() -> None:
    sched = orders.build_schedule(LUNCH, prep_min=12, pickup_buffer_min=0, travel_min=9, speed=1)
    assert sched[orders.OrderStatus.DELIVERED] - LUNCH == timedelta(minutes=21)
    fast = orders.build_schedule(LUNCH, prep_min=12, pickup_buffer_min=0, travel_min=9, speed=60)
    assert fast[orders.OrderStatus.DELIVERED] - LUNCH == timedelta(seconds=21)
    short = orders.build_schedule(LUNCH, prep_min=1, pickup_buffer_min=0, travel_min=5, speed=1)
    assert short[orders.OrderStatus.OUT_FOR_DELIVERY] - LUNCH == timedelta(minutes=3)  # after PREPARING
    with pytest.raises(ValueError):
        orders.build_schedule(LUNCH, prep_min=1, pickup_buffer_min=0, travel_min=1, speed=0)


# -------------------------------------------------------------- lifecycle


async def test_lifecycle_runs_to_delivered(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    o = await placed_order(client, headers)
    assert (
        o["status"] == "PLACED" and o["eta_min"] == 21 and o["eta_remaining_min"] == 21 and o["cancellable"]
    )
    # the cart is emptied (and its constraints dropped) once the order is placed
    assert (await client.get("/api/cart", headers=headers)).json()["items"] == []

    async def status_at(minutes: float) -> dict[str, Any]:
        await at(app, clock, minutes)
        body: dict[str, Any] = (await client.get(f"/api/orders/{o['order_id']}", headers=headers)).json()
        return body

    assert (await status_at(0.5))["status"] == "PLACED"
    assert (await status_at(1))["status"] == "ACCEPTED"
    track = await status_at(2)
    assert track["status"] == "PREPARING" and track["eta_remaining_min"] == 19 and not track["cancellable"]
    assert (await status_at(11.9))["status"] == "PREPARING"
    assert (await status_at(12))["status"] == "OUT_FOR_DELIVERY"
    assert (await status_at(20.9))["status"] == "OUT_FOR_DELIVERY"
    done = await status_at(21)
    assert done["status"] == "DELIVERED" and done["eta_remaining_min"] is None
    assert [e["status"] for e in done["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert done["timeline"][-1]["at"].startswith("2026-12-21T07:21")  # stamped with the scheduled time
    assert len((await status_at(60))["timeline"]) == 5  # nothing more happens


async def test_late_tick_catches_up_in_order(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    o = await placed_order(client, headers)
    await at(app, clock, 30)  # the simulator was down for half an hour
    done = (await client.get(f"/api/orders/{o['order_id']}", headers=headers)).json()
    assert [e["status"] for e in done["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]


async def test_fast_simulator(settings: Any, clock: FrozenClock) -> None:
    from core.app import create_app

    app = create_app(settings.model_copy(update={"sim_speed": 60}), clock)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            h = await eval_headers(c, diet="veg", city="Bengaluru")
            o = await placed_order(c, h)
            clock.advance(timedelta(seconds=21))  # 21 simulated minutes
            await app.state.simulator.tick()
            assert (await c.get(f"/api/orders/{o['order_id']}", headers=h)).json()["status"] == "DELIVERED"
    finally:
        await app.state.engine.dispose()


# ------------------------------------------------------------------- cancel


async def test_cancel_allowed_only_before_preparing(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    placed = await placed_order(client, headers)
    r = await client.post(f"/api/orders/{placed['order_id']}/cancel", headers=headers)
    assert (
        r.status_code == 200
        and r.json()["status"] == "CANCELLED"
        and r.json()["estimated_delivery_at"] is None
    )
    await at(app, clock, 30)  # a cancelled order never advances
    after = (await client.get(f"/api/orders/{placed['order_id']}", headers=headers)).json()
    assert after["status"] == "CANCELLED"
    assert [e["status"] for e in after["timeline"]] == ["PLACED", "CANCELLED"]

    clock.set(LUNCH)
    accepted = await placed_order(client, headers)
    await at(app, clock, 1.5)
    assert (await client.post(f"/api/orders/{accepted['order_id']}/cancel", headers=headers)).json()[
        "status"
    ] == "CANCELLED"

    clock.set(LUNCH)
    preparing = await placed_order(client, headers)
    await at(app, clock, 2)
    r = await client.post(f"/api/orders/{preparing['order_id']}/cancel", headers=headers)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CANCEL_NOT_ALLOWED"
    again = await client.post(f"/api/orders/{placed['order_id']}/cancel", headers=headers)
    assert again.json()["error"]["code"] == "CANCEL_NOT_ALLOWED"  # already cancelled


async def test_other_users_orders_are_invisible(client: httpx.AsyncClient) -> None:
    a = await eval_headers(client, diet="veg", city="Bengaluru")
    b = await eval_headers(client, diet="veg", city="Bengaluru")
    o = await placed_order(client, a)
    for method, path in (("GET", ""), ("POST", "/cancel"), ("GET", "/events")):
        r = await client.request(method, f"/api/orders/{o['order_id']}{path}", headers=b)
        assert r.status_code == 404, (method, path)
    assert (await client.get("/api/orders", headers=b)).json() == []
    assert [x["order_id"] for x in (await client.get("/api/orders", headers=a)).json()] == [o["order_id"]]
    assert (await client.get(f"/api/orders/{uuid.uuid4()}", headers=a)).status_code == 404
    assert (await client.get("/api/orders/not-a-uuid", headers=a)).status_code == 404
    assert (await client.get(f"/api/orders/{o['order_id']}", headers=a)).json()["status"] == "PLACED"


# --------------------------------------------------------------------- SSE


async def test_update_stream_follows_the_lifecycle(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    o = await placed_order(client, headers)
    oid = uuid.UUID(o["order_id"])
    user_id = await _user_id(app, oid)
    seen: list[str] = []

    async def consume() -> None:
        async for update in order_updates(
            app.state.sessionmaker, app.state.bus, clock, user_id, oid, poll_sec=0.05
        ):
            seen.append(update.status.value)

    task = asyncio.create_task(consume())
    for minute in (1, 2, 12, 21):
        await asyncio.sleep(0.05)
        await at(app, clock, minute)
    await asyncio.wait_for(task, timeout=5)
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert app.state.bus.subscriber_count(oid) == 0  # unsubscribed when done


async def test_sse_endpoint(client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock) -> None:
    headers = await eval_headers(client, diet="veg", city="Bengaluru")
    o = await placed_order(client, headers)
    await at(app, clock, 30)  # delivered, so the stream sends one event and ends
    r = await client.get(f"/api/orders/{o['order_id']}/events", headers=headers)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    data = [line[len("data: ") :] for line in r.text.splitlines() if line.startswith("data: ")]
    assert data and json.loads(data[-1])["status"] == "DELIVERED"
    assert "event: status" in r.text


async def _user_id(app: FastAPI, order_id: uuid.UUID) -> uuid.UUID:
    from core.db.models import Order

    async with app.state.sessionmaker() as s:
        order = await s.get(Order, order_id)
        assert order is not None
        user_id: uuid.UUID = order.user_id
        return user_id


async def test_eta_remaining_counts_simulated_minutes(settings: Any, clock: FrozenClock) -> None:
    from core.app import create_app

    app = create_app(settings.model_copy(update={"sim_speed": 60}), clock)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            h = await eval_headers(c, diet="veg", city="Bengaluru")
            o = await placed_order(c, h)
            assert o["eta_remaining_min"] == 21
            clock.advance(timedelta(seconds=12))  # 12 simulated minutes
            await app.state.simulator.tick()
            t = (await c.get(f"/api/orders/{o['order_id']}", headers=h)).json()
            assert t["status"] == "OUT_FOR_DELIVERY" and t["eta_remaining_min"] == 9
    finally:
        await app.state.engine.dispose()
