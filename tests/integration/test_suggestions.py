"""Suggestions over REST and MCP, on the real catalogue, with a stub weather source and a frozen
clock: they re-rank what a search would return for this user, and never add anything to it."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
from fastapi import FastAPI

from core.domain.clock import IST, FrozenClock
from core.domain.geo import Point
from core.domain.suggestions import Condition, Weather
from tests.conftest import LiveServer
from tests.helpers import Raw, diet_ok, dish_tags, eval_headers


class StubWeather:
    """What Open-Meteo would say; records what it was asked."""

    def __init__(self, condition: Condition | None, temperature_c: float = 24.0) -> None:
        self.condition, self.temperature_c = condition, temperature_c
        self.asked: list[tuple[str, Point]] = []

    async def current(self, city: str, point: Point, now: datetime) -> Weather | None:
        self.asked.append((city, point))
        if self.condition is None:
            return None  # off, timed out or failed
        return Weather(city, self.condition, self.temperature_c, 2.0, 61, "2026-12-21T17:00")


def at_ist(clock: FrozenClock, hh: int, mm: int = 0) -> None:
    clock.set(datetime(2026, 12, 21, hh, mm, tzinfo=IST))


async def suggestions(client: httpx.AsyncClient, h: dict[str, str]) -> dict[str, Any]:
    r = await client.get("/api/suggestions", headers=h)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_rain_reranks_only_what_a_search_returns_and_never_an_unsafe_dish(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock, raw: Raw
) -> None:
    app.state.weather = rain = StubWeather(Condition.RAIN, 22.0)
    at_ist(clock, 17)
    h = await eval_headers(client, diet="veg", allergens=["peanut"], city="Bengaluru")
    body = await suggestions(client, h)

    assert body["meal"] == "snacks" and body["weather"]["condition"] == "rain"
    assert body["headline"].startswith("Raining in Bengaluru, fancy some hot ")
    items = body["suggestions"]
    assert items and len({i["restaurant_id"] for i in items}) == len(items) <= 5  # one per restaurant
    assert "hot and comforting for the rain" in items[0]["reasons"]
    for item in items:  # an oracle over the raw dataset, not the app's own checks
        dish = raw.dish(item["dish"]["id"])
        assert diet_ok("veg", dish) and "peanut" not in dish_tags(dish), dish["name"]
        assert dish["restaurant_id"] == item["restaurant_id"]

    # the same user's ordinary search (same rules, open now, deliverable) has every one of them
    r = await client.get("/api/restaurants", params={"only_matching": "true", "limit": 50}, headers=h)
    assert {i["restaurant_id"] for i in items} <= {x["id"] for x in r.json()["results"]}

    # weather was asked for the city's point (the restaurants' centroid), never the user's address
    assert [c for c, _ in rain.asked] == ["Bengaluru"]
    address = (await client.get("/api/profile", headers=h)).json()["address"]
    assert rain.asked[0][1] != Point(address["lat"], address["lng"])


async def test_the_weather_changes_the_order_not_the_rules(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    at_ist(clock, 13)
    h = await eval_headers(client, diet="veg", allergens=[], city="Pune")
    app.state.weather = StubWeather(Condition.HOT, 37.0)
    hot = await suggestions(client, h)
    app.state.weather = StubWeather(Condition.RAIN)
    wet = await suggestions(client, h)
    assert hot["headline"].startswith("37°C in Pune: something light, like ")
    assert "light for a hot day" in hot["suggestions"][0]["reasons"]
    assert "hot and comforting for the rain" in wet["suggestions"][0]["reasons"]
    assert hot["suggestions"][0]["dish"]["id"] != wet["suggestions"][0]["dish"]["id"]


async def test_no_weather_falls_back_to_the_time_of_day(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    app.state.weather = StubWeather(None)
    at_ist(clock, 10, 30)  # the dataset's restaurants open at 10:00 (or 18:00)
    h = await eval_headers(client, diet="veg", allergens=[], city="Chennai")
    body = await suggestions(client, h)
    assert body["weather"] is None and body["meal"] == "breakfast"
    assert body["notes"] == ["No weather right now; these are suggestions for the time of day."]
    assert body["headline"].startswith("Breakfast time in Chennai: how about ")
    assert "a breakfast favourite" in body["suggestions"][0]["reasons"]


async def test_nothing_open_means_nothing_suggested_and_says_why(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    app.state.weather = StubWeather(Condition.COLD, 16.0)
    at_ist(clock, 8)  # nothing in the dataset opens before 10:00
    h = await eval_headers(client, diet="veg", allergens=[], city="Delhi")
    body = await suggestions(client, h)
    assert body["suggestions"] == [] and body["headline"] is None
    assert any("closed right now" in n for n in body["notes"]), body["notes"]


async def test_suggestions_need_a_user(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/suggestions")).status_code == 401


async def test_get_suggestions_over_mcp_is_the_same_call(live: LiveServer) -> None:
    from tests.mcp_client import eval_token as live_token
    from tests.mcp_client import mcp_session

    token = await live_token(live.base_url, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    before = live.app.state.weather
    live.app.state.weather = StubWeather(Condition.RAIN)
    try:
        at_ist(live.clock, 17)
        async with mcp_session(live.mcp_url, token) as m:
            data = (await m.call("get_suggestions")).data
        async with httpx.AsyncClient(base_url=live.base_url) as c:
            rest = await suggestions(c, {"Authorization": f"Bearer {token}"})
    finally:
        live.app.state.weather = before
    assert data == rest and data["weather"]["condition"] == "rain" and data["suggestions"]
