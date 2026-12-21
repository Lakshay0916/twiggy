"""Property test: whatever sequence of cart operations a caller tries, the cart never holds a
dish that breaks its owner's profile or the cart's own constraints.

Invariants are checked after every operation against an oracle over the raw dataset JSON.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.db.models import Cart, User
from core.db.session import make_engine, make_sessionmaker
from core.domain import accounts, cart
from core.domain.diet import parse_diet
from core.domain.errors import DomainError
from core.domain.eta import DeliveryParams
from core.domain.guardrails import SessionConstraints
from core.domain.pricing import PricingParams
from tests.helpers import Raw, diet_ok, dish_tags

LUNCH = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)
CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish"]
DIETS = ["nonveg", "eggetarian", "veg", "jain"]
STRICT = {d: i for i, d in enumerate(DIETS)}
CTX = cart.CartContext(now=LUNCH, delivery=DeliveryParams(), pricing=PricingParams())


@dataclass
class Db:
    loop: asyncio.AbstractEventLoop
    sm: async_sessionmaker[AsyncSession]

    def run(self, coro: Any) -> Any:
        return self.loop.run_until_complete(coro)


@pytest.fixture(scope="module")
def db(test_db_url: str) -> Iterator[Db]:
    loop = asyncio.new_event_loop()
    engine = make_engine(test_db_url)
    try:
        yield Db(loop, make_sessionmaker(engine))
    finally:
        loop.run_until_complete(engine.dispose())
        loop.close()


op = st.one_of(
    st.tuples(
        st.just("add"),
        st.integers(0, 10_000),  # dish index (mod pool size)
        st.integers(1, 22),  # qty (21-22 are invalid)
        st.sampled_from([None, *DIETS]),
        st.lists(st.sampled_from(ALLERGENS), max_size=2),
        st.sampled_from([None, 150, 300, 600, 2500]),  # max_total, rupees
        st.sampled_from([None, 30, 45, 90]),  # max_eta_min
        st.booleans(),  # replace_cart
    ),
    st.tuples(st.just("update"), st.integers(0, 10_000), st.integers(0, 22)),
    st.tuples(st.just("remove"), st.integers(0, 10_000)),
    st.tuples(st.just("clear")),
)


def check_invariants(raw: Raw, profile: tuple[str, list[str], str], c: Cart | None) -> None:
    if c is None:
        return
    diet, allergens, city = profile
    cons = SessionConstraints.from_json(c.constraints)
    eff_diet = max(diet, cons.diet.value if cons.diet else diet, key=STRICT.__getitem__)
    avoid = set(allergens) | set(cons.avoid)
    restaurants = set()
    total = 0
    for item in c.items:
        d = raw.dish(item.dish_id)
        r = raw.restaurants[d["restaurant_id"]]
        restaurants.add(r["id"])
        assert diet_ok(eff_diet, d), (item.dish_id, eff_diet)
        assert not dish_tags(d) & avoid, (item.dish_id, avoid)
        assert r["city"] == city and r["is_open"] and r["open_hours"] == "10:00-23:00"
        assert 1 <= item.qty <= 20
        total += item.unit_price_paise * item.qty
    assert len(restaurants) <= 1
    assert c.restaurant_id == (next(iter(restaurants)) if restaurants else None)
    if cons.max_total_paise is not None:
        assert total <= cons.max_total_paise


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    diet=st.sampled_from(DIETS),
    allergens=st.lists(st.sampled_from(ALLERGENS), max_size=3, unique=True),
    city=st.sampled_from(CITIES),
    ops=st.lists(op, min_size=1, max_size=12),
)
def test_cart_never_holds_an_unsafe_dish(
    db: Db, raw: Raw, diet: str, allergens: list[str], city: str, ops: list[tuple[Any, ...]]
) -> None:
    # mostly this city's dishes (incl. unsafe and closed ones), plus some from elsewhere
    pool = [d["id"] for d in raw.dishes if raw.city_of(d) == city] + [d["id"] for d in raw.dishes[::97]]

    async def scenario() -> None:
        async with db.sm() as s:
            user, _ = await accounts.create_eval_user(
                s,
                diet=parse_diet(diet),
                allergens=allergens,
                city=city,
                budget=None,
                now=LUNCH,
                ttl=timedelta(days=1),
            )
            await s.commit()
            uid = user.id

        for o in ops:
            async with db.sm() as s:
                u = await s.get(User, uid)
                assert u is not None
                try:
                    if o[0] == "add":
                        _, idx, qty, req_diet, extra, max_total, max_eta, replace = o
                        cons = SessionConstraints.build(
                            diet=parse_diet(req_diet) if req_diet else None,
                            avoid=extra,
                            max_total_paise=max_total * 100 if max_total else None,
                            max_eta_min=max_eta,
                        )
                        await cart.add_item(
                            s,
                            u,
                            CTX,
                            dish_id=pool[idx % len(pool)],
                            qty=qty,
                            constraints=cons,
                            replace_cart=replace,
                        )
                    elif o[0] == "update":
                        await cart.update_item_qty(s, u, CTX, dish_id=pool[o[1] % len(pool)], qty=o[2])
                    elif o[0] == "remove":
                        await cart.remove_item(s, u, CTX, dish_id=pool[o[1] % len(pool)])
                    else:
                        await cart.clear(s, u, CTX)
                    await s.commit()
                    event(f"{o[0]} accepted")
                except DomainError as e:
                    await s.rollback()
                    event(f"{o[0]} refused: {e.code.value}")

            async with db.sm() as s:
                c = (await s.execute(select(Cart).where(Cart.user_id == uid))).scalar_one_or_none()
                check_invariants(raw, (diet, allergens, city), c)

    db.run(scenario())
