"""Suggestions, without a database: the meal from a frozen clock, the weather from a mocked
Open-Meteo, and how dishes are boosted (never filtered: that stays with search)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from core.api.suggestions import headline
from core.domain.catalog import DishView
from core.domain.clock import IST, FrozenClock
from core.domain.geo import Point
from core.domain.suggestions import (
    Condition,
    Meal,
    Suggestion,
    Suggestions,
    Weather,
    classify,
    dish_boost,
    meal_at,
)
from core.weather import OpenMeteo


def ist(hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 12, 23, hh, mm, tzinfo=IST)


@pytest.mark.parametrize(
    ("at", "meal"),
    [
        (ist(5, 59), Meal.LATE_NIGHT),
        (ist(6, 0), Meal.BREAKFAST),
        (ist(10, 59), Meal.BREAKFAST),
        (ist(11, 0), Meal.LUNCH),
        (ist(14, 59), Meal.LUNCH),
        (ist(15, 0), Meal.SNACKS),
        (ist(19, 0), Meal.DINNER),
        (ist(22, 59), Meal.DINNER),
        (ist(23, 0), Meal.LATE_NIGHT),
        (ist(0, 30), Meal.LATE_NIGHT),
    ],
)
def test_the_meal_comes_from_the_clock_in_ist(at: datetime, meal: Meal) -> None:
    clock = FrozenClock(at)  # the clock is UTC inside; the meal is by the hour in India
    assert meal_at(clock.now()) is meal


@pytest.mark.parametrize(
    ("code", "temp", "rain", "condition"),
    [
        (61, 24.0, 0.0, Condition.RAIN),  # rain, by the code
        (95, 30.0, 0.0, Condition.RAIN),  # thunderstorm
        (3, 26.0, 1.2, Condition.RAIN),  # overcast, but it is raining
        (0, 36.5, 0.0, Condition.HOT),
        (0, 15.0, 0.0, Condition.COLD),
        (2, 26.0, 0.1, Condition.PLEASANT),  # a trace of rain isn't rain
    ],
)
def test_weather_is_classified(code: int, temp: float, rain: float, condition: Condition) -> None:
    assert classify(weather_code=code, temperature_c=temp, precipitation_mm=rain) is condition


def test_rain_boosts_hot_street_food_and_heat_boosts_light_food() -> None:
    pav_bhaji = ("Pav Bhaji (Regular)", ["Street Food"], 3)
    salad = ("Sprouts Salad", ["Healthy"], 0)
    rain_bhaji, why = dish_boost(*pav_bhaji, Meal.SNACKS, Condition.RAIN)
    assert why == ["hot and comforting for the rain", "an evening snack"]
    assert rain_bhaji > dish_boost(*salad, Meal.SNACKS, Condition.RAIN)[0]
    hot_salad, why = dish_boost(*salad, Meal.LUNCH, Condition.HOT)
    assert why == ["light for a hot day", "a good lunch"]
    assert hot_salad > dish_boost(*pav_bhaji, Meal.LUNCH, Condition.HOT)[0]


def test_without_weather_only_the_meal_counts() -> None:
    idli = ("Idli Sambar", ["South Indian"], 1)
    assert dish_boost(*idli, Meal.BREAKFAST, None) == dish_boost(*idli, Meal.BREAKFAST, Condition.PLEASANT)
    assert dish_boost(*idli, Meal.BREAKFAST, None)[1] == ["a breakfast favourite"]
    assert dish_boost("Chocolate Brownie", ["Desserts"], 0, Meal.BREAKFAST, None) == (0.0, [])


# ----------------------------------------------------------------- Open-Meteo (mocked)

BENGALURU = Point(12.97, 77.59)


def open_meteo(responses: list[Any], seen: list[httpx.Request]) -> OpenMeteo:
    """An OpenMeteo whose HTTP calls get ``responses`` in order (a dict is a 200 JSON body)."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)

    return OpenMeteo(
        "https://api.open-meteo.com/v1/forecast",
        ttl=timedelta(minutes=30),
        client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def reading(code: int = 61, temp: float = 22.4, rain: float = 2.1) -> dict[str, Any]:
    return {
        "current": {
            "time": "2026-12-23T17:00",
            "temperature_2m": temp,
            "precipitation": rain,
            "weather_code": code,
        }
    }


async def test_open_meteo_is_asked_for_the_city_point_and_parsed() -> None:
    seen: list[httpx.Request] = []
    w = await open_meteo([reading()], seen).current("Bengaluru", BENGALURU, ist(17))
    assert w == Weather("Bengaluru", Condition.RAIN, 22.4, 2.1, 61, "2026-12-23T17:00")
    params = dict(seen[0].url.params)
    assert params == {
        "latitude": "12.97",
        "longitude": "77.59",
        "current": "temperature_2m,precipitation,weather_code",
        "timezone": "Asia/Kolkata",
    }  # the city's point and nothing else: no address, no user


async def test_weather_is_cached_per_city_for_30_minutes() -> None:
    seen: list[httpx.Request] = []
    om = open_meteo([reading(), reading(code=0, temp=36.0, rain=0.0), reading()], seen)
    first = await om.current("Bengaluru", BENGALURU, ist(17))
    assert await om.current("Bengaluru", BENGALURU, ist(17, 29)) == first  # cached
    assert om.calls == 1
    later = await om.current("Bengaluru", BENGALURU, ist(17, 31))  # expired: asked again
    assert later is not None and later.condition is Condition.HOT and om.calls == 2
    await om.current("Chennai", Point(13.07, 80.28), ist(17, 31))  # another city, its own entry
    assert om.calls == 3


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(503, text="busy"),
        httpx.ConnectTimeout("timed out"),
        {"current": {"temperature_2m": "warm"}},  # doesn't parse
        {"hourly": {}},
    ],
)
async def test_a_failed_weather_call_means_no_weather_and_is_retried_after_5_minutes(failure: Any) -> None:
    seen: list[httpx.Request] = []
    om = open_meteo([failure, reading()], seen)
    assert await om.current("Bengaluru", BENGALURU, ist(17)) is None
    assert await om.current("Bengaluru", BENGALURU, ist(17, 4)) is None  # not hammered
    assert om.calls == 1
    assert await om.current("Bengaluru", BENGALURU, ist(17, 6)) is not None
    assert om.calls == 2


# ----------------------------------------------------------------------- headlines


def suggestions(weather: Weather | None, meal: Meal = Meal.SNACKS) -> Suggestions:
    dish = DishView("D1", "Medu Vada", "veg", True, 2, [], 9900, 10, 4.5, 25)
    return Suggestions("Bengaluru", meal, weather, [Suggestion(dish, "R1", "Dosa Junction 7", 6.0, [])])


def test_the_headline_names_the_weather_and_a_real_suggestion() -> None:
    rain = Weather("Bengaluru", Condition.RAIN, 22.4, 2.1, 61, "")
    assert (
        headline(suggestions(rain)) == "Raining in Bengaluru, fancy some hot Medu Vada from Dosa Junction 7?"
    )
    hot = Weather("Bengaluru", Condition.HOT, 36.0, 0, 0, "")
    assert (
        headline(suggestions(hot))
        == "36°C in Bengaluru: something light, like Medu Vada from Dosa Junction 7?"
    )
    assert headline(suggestions(None, Meal.BREAKFAST)) == (
        "Breakfast time in Bengaluru: how about Medu Vada from Dosa Junction 7?"
    )
    assert (
        headline(suggestions(None, Meal.LATE_NIGHT))
        == "Late-night craving? Medu Vada from Dosa Junction 7 is open now."
    )
    assert headline(Suggestions("Bengaluru", Meal.LUNCH, None, [])) is None
