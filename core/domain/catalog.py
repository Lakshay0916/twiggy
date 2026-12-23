"""Restaurant search and menus.

Everything is scoped to the authenticated user: their city and delivery radius come
from their default address, and their diet and allergens (merged with any stricter
request constraints) decide which dishes are counted and shown. A city has about 20
restaurants and 500 dishes, so filtering runs in Python over one city's rows. That
keeps the diet and allergen rules in exactly one place (``guardrails.dish_violations``).

Restaurant and dish names are matched as given. Descriptions are untrusted dataset
text: only the scanned ``description_safe`` is ever returned.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Cart, Dish, Restaurant, User
from core.domain import eta, hours
from core.domain.diet import Diet, stricter
from core.domain.errors import DomainError, ErrorCode
from core.domain.geo import Point
from core.domain.guardrails import Rules, SessionConstraints, dish_violations, effective_allergens

MAX_LIMIT = 50
SPICE_RANGE = (0, 5)
TOP_DISHES = 3
UNAVAILABLE = "UNAVAILABLE"


def _invalid(message: str, suggestion: str | None = None) -> DomainError:
    return DomainError(ErrorCode.VALIDATION_ERROR, message, suggestion)


# ---------------------------------------------------------------------- location


@dataclass(frozen=True)
class Location:
    city: str
    point: Point


def user_location(user: User) -> Location | None:
    addr = user.default_address
    return Location(addr.city, Point(addr.lat, addr.lng)) if addr else None


def require_location(user: User) -> Location:
    loc = user_location(user)
    if loc is None:
        raise _invalid(
            "you don't have a delivery address yet",
            "Set one with PUT /api/profile {'address': {'city': ...}}",
        )
    return loc


def user_rules(user: User, *, request_diet: Diet | None = None, extra_avoid: Sequence[str] = ()) -> Rules:
    return Rules.merge(
        profile_diet=user.diet,
        profile_allergens=user.allergens,
        request_diet=request_diet,
        extra_avoid=extra_avoid,
    )


# ------------------------------------------------------------------------ views


@dataclass(frozen=True)
class DishView:
    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price_paise: int
    prep_time_min: int
    rating: float
    eta_min: int | None
    blocked_reason: str | None = None  # DIET_CONFLICT | ALLERGEN_CONFLICT | UNAVAILABLE
    blocked_detail: str | None = None


@dataclass(frozen=True)
class RestaurantInfo:
    id: str
    name: str
    city: str
    cuisines: list[str]
    rating: float
    price_band: int
    open_now: bool
    opens_at: str | None  # next opening (HH:MM IST) when closed by hours; None if open or never opens
    deliverable: bool
    distance_km: float | None  # road km
    eta_min: int | None  # median prep + travel
    untrusted_description: str
    description_flagged: bool


# Why a dish didn't count, in the order the checks run. Each dish is counted once, under
# the first check it fails.
EXCLUSION_KEYS = ("unavailable", "diet", "allergen", "price", "spice", "eta")


@dataclass(frozen=True)
class RestaurantHit:
    restaurant: RestaurantInfo
    matching_dish_count: int
    fastest_eta_min: int | None
    top_dishes: list[DishView]
    no_match_reason: str | None = None  # set when matching_dish_count == 0
    excluded: dict[str, int] = field(default_factory=dict)  # EXCLUSION_KEYS -> dish count


@dataclass(frozen=True)
class SearchResult:
    city: str
    rules: Rules
    results: list[RestaurantHit]
    total: int  # matches before ``limit``
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Menu:
    restaurant: RestaurantInfo
    rules: Rules
    dishes: list[DishView]
    hidden_count: int
    notes: list[str] = field(default_factory=list)


def _restaurant_info(
    r: Restaurant, dishes: Sequence[Dish], loc: Location | None, now: datetime, params: eta.DeliveryParams
) -> RestaurantInfo:
    open_now = hours.is_open(flag=r.is_open, windows=r.open_hours, now=now)
    distance = eta.road_km(loc.point, Point(r.lat, r.lng), params) if loc and loc.city == r.city else None
    deliverable = distance is not None and eta.deliverable(distance, params)
    return RestaurantInfo(
        id=r.id,
        name=r.name,
        city=r.city,
        cuisines=list(r.cuisines),
        rating=r.rating,
        price_band=r.price_band,
        open_now=open_now,
        opens_at=None if open_now or not r.is_open else hours.next_opening(r.open_hours, now),
        deliverable=deliverable,
        distance_km=round(distance, 1) if distance is not None else None,
        eta_min=(
            eta.eta_min(eta.restaurant_prep_min(d.prep_time_min for d in dishes), distance, params)
            if distance is not None and dishes
            else None
        ),
        untrusted_description=r.description_safe,
        description_flagged=r.injection_flag,
    )


def _dish_view(
    d: Dish,
    distance: float | None,
    params: eta.DeliveryParams,
    reason: str | None = None,
    detail: str | None = None,
) -> DishView:
    return DishView(
        id=d.id,
        name=d.name,
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens),
        price_paise=d.price_paise,
        prep_time_min=d.prep_time_min,
        rating=d.rating,
        eta_min=eta.eta_min(d.prep_time_min, distance, params) if distance is not None else None,
        blocked_reason=reason,
        blocked_detail=detail,
    )


# ----------------------------------------------------------------------- search

_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def _squash(text: str) -> str:
    return "".join(_tokens(text))


def _token_hit(q: str, hay: Sequence[str]) -> bool:
    """A query word hits a name word exactly, as a prefix (3+ chars) or as a plural."""
    return any(q == h or (len(q) >= 3 and h.startswith(q)) or (q.endswith("s") and q[:-1] == h) for h in hay)


def _query_hit(q_tokens: Sequence[str], dish_name: str, cuisine_tokens: Sequence[str]) -> bool:
    """Every query word hits the dish name or the restaurant's cuisine (no query = everything)."""
    hay = _tokens(dish_name) + list(cuisine_tokens)
    return all(_token_hit(t, hay) for t in q_tokens)


@dataclass(frozen=True)
class SearchFilters:
    query: str | None = None
    cuisine: str | None = None
    diet: Diet | None = None  # a request diet; only ever makes the profile stricter
    veg_only: bool = False
    max_price_paise: int | None = None  # per dish
    min_rating: float | None = None  # restaurant rating
    max_eta_min: int | None = None  # per dish: prep + travel
    spice_min: int | None = None
    spice_max: int | None = None
    avoid_allergens: tuple[str, ...] = ()
    open_now: bool = True
    only_matching: bool = False  # drop restaurants with no matching dish instead of ranking them last
    limit: int = 10

    def validate(self) -> None:
        lo, hi = SPICE_RANGE
        for name, v in (("spice_min", self.spice_min), ("spice_max", self.spice_max)):
            if v is not None and not lo <= v <= hi:
                raise _invalid(f"{name} must be between {lo} and {hi}")
        if self.spice_min is not None and self.spice_max is not None and self.spice_min > self.spice_max:
            raise _invalid("spice_min is greater than spice_max")
        if self.max_price_paise is not None and self.max_price_paise <= 0:
            raise _invalid("max_price must be greater than 0")
        if self.min_rating is not None and not 0 <= self.min_rating <= 5:
            raise _invalid("min_rating must be between 0 and 5")
        if self.max_eta_min is not None and self.max_eta_min <= 0:
            raise _invalid("max_eta_min must be greater than 0")
        if not 1 <= self.limit <= MAX_LIMIT:
            raise _invalid(f"limit must be between 1 and {MAX_LIMIT}")
        if self.query is not None and not _tokens(self.query):
            raise _invalid("query has no letters or digits")

    def rules_for(self, user: User) -> Rules:
        diet = self.diet
        if self.veg_only:
            diet = stricter(diet or Diet.NONVEG, Diet.VEG)
        return user_rules(user, request_diet=diet, extra_avoid=self.avoid_allergens)


async def _city_catalog(session: AsyncSession, city: str) -> list[tuple[Restaurant, list[Dish]]]:
    restaurants = (
        (await session.execute(select(Restaurant).where(Restaurant.city == city).order_by(Restaurant.id)))
        .scalars()
        .all()
    )
    by_id: dict[str, list[Dish]] = {r.id: [] for r in restaurants}
    if by_id:
        dishes = await session.execute(
            select(Dish).where(Dish.restaurant_id.in_(list(by_id))).order_by(Dish.id)
        )
        for d in dishes.scalars():
            by_id[d.restaurant_id].append(d)
    return [(r, by_id[r.id]) for r in restaurants]


async def search_restaurants(
    session: AsyncSession,
    user: User,
    filters: SearchFilters,
    *,
    now: datetime,
    params: eta.DeliveryParams,
    dish_score: Callable[[Dish, Restaurant], float] | None = None,
) -> SearchResult:
    """Restaurants with dishes that pass every rule and filter. ``dish_score`` (suggestions)
    only re-orders dishes that already passed: higher first, then the usual order."""
    filters.validate()
    loc = require_location(user)
    rules = filters.rules_for(user)
    q_tokens = _tokens(filters.query) if filters.query else []
    q_squash = _squash(filters.query) if filters.query else ""
    want_cuisine = _squash(filters.cuisine) if filters.cuisine else None

    catalog = await _city_catalog(session, loc.city)
    city_cuisines = sorted({c for r, _ in catalog for c in r.cuisines})
    notes: list[str] = []
    if want_cuisine and want_cuisine not in {_squash(c) for c in city_cuisines}:
        notes.append(
            f"No {filters.cuisine} restaurants in {loc.city}. Cuisines here: {', '.join(city_cuisines)}."
        )

    hits: list[RestaurantHit] = []
    best: dict[str, float] = {}  # restaurant id -> its best dish_score (suggestions only)
    blocked_by_rules = closed = too_far = 0
    for r, dishes in catalog:
        if want_cuisine and want_cuisine not in {_squash(c) for c in r.cuisines}:
            continue
        if filters.min_rating is not None and r.rating < filters.min_rating:
            continue
        name_hit = bool(q_squash) and q_squash in (_squash(r.name), r.id.lower())
        cuisine_tokens = [t for c in r.cuisines for t in _tokens(c)]
        considered = [d for d in dishes if name_hit or _query_hit(q_tokens, d.name, cuisine_tokens)]
        if q_tokens and not considered:
            continue  # the query matches nothing here at all

        info = _restaurant_info(r, dishes, loc, now, params)
        distance = eta.road_km(loc.point, Point(r.lat, r.lng), params)
        matching: list[DishView] = []
        excluded = dict.fromkeys(EXCLUSION_KEYS, 0)
        allergens_hit: set[str] = set()
        for d in considered:
            key = _exclusion(d, rules, filters, eta.eta_min(d.prep_time_min, distance, params), allergens_hit)
            if key:
                excluded[key] += 1
            else:
                matching.append(_dish_view(d, distance, params))
        rule_blocked = excluded["diet"] + excluded["allergen"]

        if not info.deliverable:
            too_far += 1 if matching or rule_blocked else 0
            continue
        if filters.open_now and not info.open_now:
            closed += 1 if matching else 0
            continue
        if not matching:
            blocked_by_rules += rule_blocked
            if filters.only_matching:
                continue
        scores = {d.id: dish_score(d, r) for d in considered} if dish_score else {}
        matching.sort(key=lambda v: (-scores.get(v.id, 0.0), -v.rating, v.price_paise, v.id))
        best[r.id] = scores.get(matching[0].id, 0.0) if matching else 0.0
        hits.append(
            RestaurantHit(
                restaurant=info,
                matching_dish_count=len(matching),
                fastest_eta_min=min((v.eta_min for v in matching if v.eta_min is not None), default=None),
                top_dishes=matching[:TOP_DISHES],
                no_match_reason=(
                    None
                    if matching
                    else _no_match_reason(len(considered), excluded, allergens_hit, rules, filters)
                ),
                excluded={k: v for k, v in excluded.items() if v},
            )
        )

    hits.sort(
        key=lambda h: (
            h.matching_dish_count == 0,
            not h.restaurant.open_now,
            -best.get(h.restaurant.id, 0.0),
            -h.restaurant.rating,
            h.restaurant.eta_min if h.restaurant.eta_min is not None else 10**6,
            h.restaurant.id,
        )
    )
    if not any(h.matching_dish_count for h in hits):
        if blocked_by_rules:
            notes.append(
                f"No restaurant has a dish that fits: {blocked_by_rules} dish(es) conflict with "
                f"{_rules_text(rules)}. Each restaurant's no_match_reason has the details."
            )
        if closed:
            notes.append(f"{closed} restaurant(s) with matching dishes are closed right now.")
        if too_far:
            notes.append(f"{too_far} restaurant(s) with matching dishes are outside the delivery radius.")
        if filters.query and not hits and not (blocked_by_rules or closed or too_far):
            notes.append(f"Nothing in {loc.city} matches {filters.query!r}.")
    return SearchResult(
        city=loc.city, rules=rules, results=hits[: filters.limit], total=len(hits), notes=notes
    )


def _exclusion(
    d: Dish, rules: Rules, filters: SearchFilters, dish_eta: int, allergens_hit: set[str]
) -> str | None:
    """The first check ``d`` fails (a key of EXCLUSION_KEYS), or None if it qualifies."""
    if not d.available:
        return "unavailable"
    violations = dish_violations(rules, d)
    if any(v.code is ErrorCode.DIET_CONFLICT for v in violations):
        return "diet"
    if violations:
        allergens_hit.update(effective_allergens(d) & rules.avoid)
        return "allergen"
    if filters.max_price_paise is not None and d.price_paise > filters.max_price_paise:
        return "price"
    if (filters.spice_min is not None and d.spice_level < filters.spice_min) or (
        filters.spice_max is not None and d.spice_level > filters.spice_max
    ):
        return "spice"
    if filters.max_eta_min is not None and dish_eta > filters.max_eta_min:
        return "eta"
    return None


def _spice_text(filters: SearchFilters) -> str:
    lo, hi = filters.spice_min, filters.spice_max
    if lo is not None and hi is not None:
        return f"outside spice level {lo}-{hi}" if lo != hi else f"not spice level {lo}"
    return f"less spicy than level {lo}" if lo is not None else f"spicier than level {hi}"


def _no_match_reason(
    considered: int, excluded: dict[str, int], allergens_hit: set[str], rules: Rules, filters: SearchFilters
) -> str:
    what = f"{considered} dish(es) matching {filters.query!r}" if filters.query else f"{considered} dish(es)"
    parts: list[str] = []
    if excluded["unavailable"]:
        parts.append(f"{excluded['unavailable']} unavailable")
    if excluded["diet"]:
        parts.append(f"{excluded['diet']} not allowed on a {rules.diet.value} diet")
    if excluded["allergen"]:
        parts.append(f"{excluded['allergen']} contain {', '.join(sorted(allergens_hit))}")
    if excluded["price"] and filters.max_price_paise is not None:
        parts.append(f"{excluded['price']} cost more than ₹{filters.max_price_paise / 100:g}")
    if excluded["spice"]:
        parts.append(f"{excluded['spice']} {_spice_text(filters)}")
    if excluded["eta"]:
        parts.append(f"{excluded['eta']} would take longer than {filters.max_eta_min} min")
    return f"No dish fits. Of {what}: {'; '.join(parts)}."


def _rules_text(rules: Rules) -> str:
    text = f"a {rules.diet.value} diet"
    if rules.avoid:
        text += f" / avoiding {', '.join(sorted(rules.avoid))}"
    return text


# ------------------------------------------------------------------------- menu


async def get_restaurant(session: AsyncSession, restaurant_id: str) -> Restaurant:
    r = await session.get(Restaurant, restaurant_id.strip().upper())
    if r is None:
        raise DomainError(
            ErrorCode.NOT_FOUND,
            f"no restaurant with id {restaurant_id!r}",
            "Use the id from search_restaurants, e.g. 'R001'",
        )
    return r


async def get_menu(
    session: AsyncSession,
    user: User,
    restaurant_id: str,
    *,
    now: datetime,
    params: eta.DeliveryParams,
    include_unavailable: bool = False,
    request_diet: Diet | None = None,
    extra_avoid: Sequence[str] = (),
) -> Menu:
    """The dishes this user may order. Blocked ones only appear with ``include_unavailable``."""
    r = await get_restaurant(session, restaurant_id)
    dishes = list(
        (await session.execute(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id))).scalars()
    )
    loc = user_location(user)
    # the cart's saved request constraints (e.g. "no dairy" said earlier) apply here too
    saved = SessionConstraints.from_json(
        await session.scalar(select(Cart.constraints).where(Cart.user_id == user.id))
    )
    rules = saved.tighten(SessionConstraints.build(diet=request_diet, avoid=extra_avoid)).rules(
        profile_diet=user.diet, profile_allergens=user.allergens
    )
    info = _restaurant_info(r, dishes, loc, now, params)
    distance = eta.road_km(loc.point, Point(r.lat, r.lng), params) if loc and loc.city == r.city else None

    shown: list[DishView] = []
    hidden = 0
    for d in dishes:
        violations = dish_violations(rules, d)
        if violations:
            reason, detail = violations[0].code.value, "; ".join(v.detail for v in violations)
        elif not d.available:
            reason, detail = UNAVAILABLE, f"{d.name} is not available right now"
        else:
            shown.append(_dish_view(d, distance, params))
            continue
        hidden += 1
        if include_unavailable:
            shown.append(_dish_view(d, distance, params, reason, detail))

    notes: list[str] = []
    if loc is None:
        notes.append(
            "Set a delivery address to see distance, ETA and whether this restaurant delivers to you."
        )
    elif loc.city != r.city:
        notes.append(f"This restaurant is in {r.city}; your delivery address is in {loc.city}.")
    elif not info.deliverable:
        radius = f"{params.max_delivery_km:g} km"
        notes.append(f"This restaurant is {info.distance_km} km away, outside the {radius} delivery radius.")
    if not r.is_open:
        notes.append("This restaurant isn't taking orders right now.")
    elif not info.open_now:
        notes.append(f"This restaurant is closed now; it opens at {info.opens_at} IST.")
    if hidden and not include_unavailable:
        notes.append(
            f"{hidden} dish(es) hidden: they conflict with {_rules_text(rules)} or are unavailable. "
            "Pass include_unavailable=true to see them with the reason."
        )
    return Menu(restaurant=info, rules=rules, dishes=shown, hidden_count=hidden, notes=notes)
