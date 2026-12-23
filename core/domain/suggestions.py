"""What to suggest right now: time-of-day and weather boosts on top of an ordinary search.

Suggestions only **re-rank**. They run ``catalog.search_restaurants`` with the user's diet,
allergens, opening hours and delivery radius exactly as any search does, and pass a
``dish_score`` that changes the order of dishes that already passed. So a suggestion can never
be a dish the user couldn't order: rain doesn't make a peanut chikki safe for a peanut allergy.

The meal comes from the injectable clock (IST). The weather comes from a ``WeatherSource``
(Open-Meteo in the app, a stub in tests), asked for the **city centroid** only, never the
user's address. No weather (off, timed out, failed) means time-of-day suggestions only.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Dish, Restaurant, User
from core.domain import catalog, eta
from core.domain.clock import IST
from core.domain.geo import Point, centroid


class Meal(StrEnum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    SNACKS = "snacks"
    DINNER = "dinner"
    LATE_NIGHT = "late_night"


def meal_at(now: datetime) -> Meal:
    """The meal for this moment, by the hour in IST."""
    hour = now.astimezone(IST).hour
    if 6 <= hour < 11:
        return Meal.BREAKFAST
    if 11 <= hour < 15:
        return Meal.LUNCH
    if 15 <= hour < 19:
        return Meal.SNACKS
    if 19 <= hour < 23:
        return Meal.DINNER
    return Meal.LATE_NIGHT


class Condition(StrEnum):
    RAIN = "rain"
    HOT = "hot"
    COLD = "cold"
    PLEASANT = "pleasant"


HOT_C = 33.0
COLD_C = 18.0
RAIN_MM = 0.3
# WMO weather codes: drizzle 51-57, rain 61-67, showers 80-82, thunderstorm 95-99; snow 71-77, 85-86
RAIN_CODES = frozenset([*range(51, 68), 80, 81, 82, 95, 96, 99])
SNOW_CODES = frozenset([*range(71, 78), 85, 86])


@dataclass(frozen=True)
class Weather:
    city: str
    condition: Condition
    temperature_c: float
    precipitation_mm: float
    weather_code: int
    observed_at: str  # Open-Meteo's local time of the reading


def classify(*, weather_code: int, temperature_c: float, precipitation_mm: float) -> Condition:
    if weather_code in RAIN_CODES or precipitation_mm >= RAIN_MM:
        return Condition.RAIN
    if weather_code in SNOW_CODES or temperature_c <= COLD_C:
        return Condition.COLD
    if temperature_c >= HOT_C:
        return Condition.HOT
    return Condition.PLEASANT


class WeatherSource(Protocol):
    async def current(self, city: str, point: Point, now: datetime) -> Weather | None:
        """The weather now at ``point`` (a city centroid), or None if it isn't known."""
        ...


class NoWeather:
    """Weather off: time-of-day suggestions only."""

    async def current(self, city: str, point: Point, now: datetime) -> Weather | None:
        return None


# Words in the dataset's dish names (docs/DATA_NOTES.md) and its cuisines that suit a meal or
# the weather. A dish matches a word if one of its name's words starts with it.
def _w(text: str) -> frozenset[str]:
    return frozenset(text.split())


MEAL_WORDS: dict[Meal, frozenset[str]] = {
    Meal.BREAKFAST: _w(
        "idli dosa upma vada medu rava sambar paratha puri poha pongal uttapam sandwich omelette chai coffee"
    ),
    Meal.LUNCH: _w("thali biryani rice dal khichdi curry chole rajma pulao bowl millet meals salad"),
    Meal.SNACKS: _w("chaat pani bhel pav bhaji dabeli vada roll kathi samosa sprouts chikki manchurian momo"),
    Meal.DINNER: _w(
        "biryani curry tikka butter paneer kadai makhani rogan josh dum naan roti noodles fried "
        "schezwan hakka"
    ),
    Meal.LATE_NIGHT: _w(
        "roll kathi biryani noodles brownie gulab jamun rasmalai custard chocolate manchurian"
    ),
}
MEAL_CUISINES: dict[Meal, frozenset[str]] = {
    Meal.BREAKFAST: frozenset({"South Indian"}),
    Meal.LUNCH: frozenset({"North Indian", "Biryani", "Healthy"}),
    Meal.SNACKS: frozenset({"Street Food"}),
    Meal.DINNER: frozenset({"North Indian", "Biryani", "Chinese"}),
    Meal.LATE_NIGHT: frozenset({"Desserts", "Chinese"}),
}
WEATHER_WORDS: dict[Condition, frozenset[str]] = {
    Condition.RAIN: _w(
        "khichdi vada bhaji pav chole bhature dal sambar noodles manchurian schezwan chilli soup chai "
        "pakora momo samosa maggi"
    ),
    Condition.COLD: _w(
        "soup khichdi dal makhani biryani curry rogan josh paratha gulab jamun chai coffee halwa"
    ),
    Condition.HOT: _w(
        "salad fruit sprouts bowl quinoa millet lemon curd lassi juice shake kulfi rasmalai custard"
    ),
}
WEATHER_CUISINES: dict[Condition, frozenset[str]] = {
    Condition.RAIN: frozenset({"Street Food", "Chinese"}),
    Condition.COLD: frozenset({"North Indian"}),
    Condition.HOT: frozenset({"Healthy", "Desserts"}),
}
REASONS: dict[Meal | Condition, str] = {
    Meal.BREAKFAST: "a breakfast favourite",
    Meal.LUNCH: "a good lunch",
    Meal.SNACKS: "an evening snack",
    Meal.DINNER: "a dinner favourite",
    Meal.LATE_NIGHT: "a late-night bite",
    Condition.RAIN: "hot and comforting for the rain",
    Condition.COLD: "warming on a cool day",
    Condition.HOT: "light for a hot day",
}
MEAL_POINTS, WEATHER_POINTS, CUISINE_POINTS, SPICE_POINTS = 2.0, 3.0, 1.0, 1.0

_WORD = re.compile(r"[a-z]+")


def _matches(name: str, words: frozenset[str]) -> bool:
    return any(w.startswith(k) for w in _WORD.findall(name.lower()) for k in words if len(w) >= len(k))


def dish_boost(
    name: str, cuisines: Sequence[str], spice_level: int, meal: Meal, condition: Condition | None
) -> tuple[float, list[str]]:
    """How well a dish suits this meal and weather (0 = not at all), and why."""
    score, why = 0.0, []
    if _matches(name, MEAL_WORDS[meal]):
        score += MEAL_POINTS
        why.append(REASONS[meal])
    if set(cuisines) & MEAL_CUISINES[meal]:
        score += CUISINE_POINTS
    if condition is not None and condition is not Condition.PLEASANT:
        if _matches(name, WEATHER_WORDS[condition]):
            score += WEATHER_POINTS
            why.insert(0, REASONS[condition])
        if set(cuisines) & WEATHER_CUISINES[condition]:
            score += CUISINE_POINTS
        if condition in (Condition.RAIN, Condition.COLD) and spice_level >= 3:
            score += SPICE_POINTS
        if condition is Condition.HOT and spice_level <= 1:
            score += SPICE_POINTS
    return score, why


@dataclass(frozen=True)
class Suggestion:
    dish: catalog.DishView
    restaurant_id: str
    restaurant_name: str
    score: float
    reasons: list[str]


@dataclass(frozen=True)
class Suggestions:
    city: str
    meal: Meal
    weather: Weather | None
    items: list[Suggestion]
    notes: list[str] = field(default_factory=list)


async def city_point(session: AsyncSession, city: str) -> Point | None:
    """The centroid of a city's restaurants: where its weather is asked for (city-level only)."""
    rows = (
        await session.execute(select(Restaurant.lat, Restaurant.lng).where(Restaurant.city == city))
    ).all()
    if not rows:
        return None
    c = centroid([Point(lat, lng) for lat, lng in rows])
    return Point(round(c.lat, 2), round(c.lng, 2))


async def suggest(
    session: AsyncSession,
    user: User,
    *,
    now: datetime,
    params: eta.DeliveryParams,
    weather: WeatherSource,
    limit: int = 5,
) -> Suggestions:
    """Up to ``limit`` dishes (one per restaurant) the user can order now, best suited first."""
    loc = catalog.require_location(user)
    meal = meal_at(now)
    point = await city_point(session, loc.city)
    current = await weather.current(loc.city, point, now) if point else None
    condition = current.condition if current else None

    def score(d: Dish, r: Restaurant) -> float:
        return dish_boost(d.name, r.cuisines, d.spice_level, meal, condition)[0]

    found = await catalog.search_restaurants(
        session,
        user,
        catalog.SearchFilters(only_matching=True, limit=catalog.MAX_LIMIT),
        now=now,
        params=params,
        dish_score=score,
    )
    cuisines = {h.restaurant.id: h.restaurant.cuisines for h in found.results}
    items: list[Suggestion] = []
    for hit in found.results:
        top = hit.top_dishes[0]
        points, why = dish_boost(top.name, cuisines[hit.restaurant.id], top.spice_level, meal, condition)
        items.append(
            Suggestion(top, hit.restaurant.id, hit.restaurant.name, points, why or ["highly rated near you"])
        )
    items.sort(key=lambda s: (-s.score, -s.dish.rating, s.dish.price_paise, s.dish.id))
    if any(s.score > 0 for s in items):  # nothing suits the hour or weather: top-rated instead
        items = [s for s in items if s.score > 0]
    notes = [] if current else ["No weather right now; these are suggestions for the time of day."]
    notes += found.notes  # e.g. nothing open yet: search says why
    return Suggestions(city=loc.city, meal=meal, weather=current, items=items[:limit], notes=notes)
