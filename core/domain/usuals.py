"""Usuals: what a user orders again and again, worked out from their delivered orders.

A *basket* is one restaurant plus a set of dishes (quantities aside). Each delivered order
votes for its basket with a weight that halves every ``HALF_LIFE_DAYS``, so a habit from last
week beats one from last year. A basket ordered at least ``MIN_ORDERS`` times is a usual. Its
quantities are the ones from the latest such order.

A usual is **only suggested if it could be ordered now, as it is**: every dish still on the
menu and available, every dish allowed by the user's *current* diet and allergens (a dish
whose allergens changed, or a profile that added one, rules it out), and the restaurant open
and delivering to the user's address. Those checks are ``GuardrailService.check_cart``, the
same one the cart runs, on the dishes as they are in the catalogue today, never on the
order's old snapshot. A usual that fails is returned in ``skipped`` with the reason, so an
agent can say why it isn't offering it. Being over the profile budget isn't a reason to skip:
checkout asks for the budget acknowledgement as usual.

Prices are today's, not the old order's.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Dish, Order, Restaurant, User
from core.domain import eta
from core.domain.cart import placement
from core.domain.errors import ErrorCode
from core.domain.guardrails import GuardrailService, Rules, SessionConstraints
from core.domain.orders import OrderStatus
from core.domain.pricing import PricingParams, Totals, price

MIN_ORDERS = 2  # a usual is a habit: one past order isn't one
HALF_LIFE_DAYS = 30.0
HISTORY = 100  # the latest delivered orders considered
MAX_USUALS = 3


# ------------------------------------------------------------------- ranking


@dataclass(frozen=True)
class PastOrder:
    restaurant_id: str
    items: tuple[tuple[str, int], ...]  # (dish_id, qty)
    placed_at: datetime


@dataclass(frozen=True)
class Basket:
    restaurant_id: str
    items: tuple[tuple[str, int], ...]  # quantities from the latest order of this basket
    times: int
    last_at: datetime
    score: float


def recency_weight(placed_at: datetime, now: datetime) -> float:
    age_days = max((now - placed_at) / timedelta(days=1), 0.0)
    return float(0.5 ** (age_days / HALF_LIFE_DAYS))


def rank_baskets(past: Sequence[PastOrder], now: datetime) -> list[Basket]:
    """Baskets ordered at least ``MIN_ORDERS`` times, best first (score, then most recent)."""
    groups: dict[tuple[str, frozenset[str]], list[PastOrder]] = {}
    for o in past:
        if o.items:
            key = (o.restaurant_id, frozenset(d for d, _ in o.items))
            groups.setdefault(key, []).append(o)
    out = []
    for (restaurant_id, _), orders in groups.items():
        if len(orders) < MIN_ORDERS:
            continue
        latest = max(orders, key=lambda o: o.placed_at)
        out.append(
            Basket(
                restaurant_id=restaurant_id,
                items=tuple(sorted(latest.items)),
                times=len(orders),
                last_at=latest.placed_at,
                score=sum(recency_weight(o.placed_at, now) for o in orders),
            )
        )
    return sorted(out, key=lambda b: (b.score, b.last_at), reverse=True)


# ------------------------------------------------------------ eligibility


@dataclass(frozen=True)
class UsualItem:
    dish_id: str
    name: str
    qty: int
    unit_price_paise: int


@dataclass(frozen=True)
class Usual:
    restaurant_id: str
    restaurant_name: str
    items: list[UsualItem]
    times_ordered: int
    last_ordered_at: datetime
    totals: Totals  # at today's prices
    eta_min: int | None


@dataclass(frozen=True)
class SkippedUsual:
    restaurant_id: str
    restaurant_name: str
    dish_names: list[str]
    times_ordered: int
    code: ErrorCode
    reason: str


@dataclass(frozen=True)
class Usuals:
    usuals: list[Usual]
    skipped: list[SkippedUsual]


async def _past_orders(session: AsyncSession, user: User) -> list[PastOrder]:
    rows = await session.execute(
        select(Order)
        .where(Order.user_id == user.id, Order.status == OrderStatus.DELIVERED.value)
        .order_by(Order.placed_at.desc())
        .limit(HISTORY)
    )
    return [
        PastOrder(o.restaurant_id, tuple((i.dish_id, i.qty) for i in o.items), o.placed_at)
        for o in rows.scalars()
    ]


async def find_usuals(
    session: AsyncSession,
    user: User,
    *,
    now: datetime,
    delivery: eta.DeliveryParams,
    pricing: PricingParams,
    limit: int = MAX_USUALS,
) -> Usuals:
    """The user's usuals that can be ordered right now, and the ones that can't, with why."""
    baskets = rank_baskets(await _past_orders(session, user), now)
    if not baskets:
        return Usuals([], [])
    dish_ids = {d for b in baskets for d, _ in b.items}
    dishes = {d.id: d for d in (await session.execute(select(Dish).where(Dish.id.in_(dish_ids)))).scalars()}
    rids = {b.restaurant_id for b in baskets}
    restaurants = {
        r.id: r for r in (await session.execute(select(Restaurant).where(Restaurant.id.in_(rids)))).scalars()
    }
    guard = GuardrailService(delivery, pricing, now)
    rules = Rules.merge(profile_diet=user.diet, profile_allergens=user.allergens)
    where = placement(user)

    usuals: list[Usual] = []
    skipped: list[SkippedUsual] = []
    for b in baskets:
        if len(usuals) >= limit:
            break
        restaurant = restaurants[b.restaurant_id]
        lines = [(dishes.get(d), q) for d, q in b.items]
        names = [d.name if d else did for (did, _), (d, _) in zip(b.items, lines, strict=True)]
        gone = [n for n, (d, _) in zip(names, lines, strict=True) if d is None or not d.available]
        if gone:
            skipped.append(
                SkippedUsual(
                    restaurant.id,
                    restaurant.name,
                    names,
                    b.times,
                    ErrorCode.NOT_FOUND,
                    f"{', '.join(gone)} is no longer available",
                )
            )
            continue
        current = [(d, q) for d, q in lines if d is not None]
        totals = price(((d.price_paise, q) for d, q in current), pricing)
        check = guard.check_cart(
            rules=rules,
            constraints=SessionConstraints(),
            restaurant=restaurant,
            lines=current,
            totals=totals,
            where=where,
            profile_budget_paise=user.default_budget_paise,
        )
        if check.problems:
            first = check.problems[0]
            skipped.append(
                SkippedUsual(restaurant.id, restaurant.name, names, b.times, first.code, first.message)
            )
            continue
        usuals.append(
            Usual(
                restaurant_id=restaurant.id,
                restaurant_name=restaurant.name,
                items=[UsualItem(d.id, d.name, q, d.price_paise) for d, q in current],
                times_ordered=b.times,
                last_ordered_at=b.last_at,
                totals=totals,
                eta_min=check.eta_min,
            )
        )
    return Usuals(usuals, skipped)
