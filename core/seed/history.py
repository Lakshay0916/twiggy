"""Order history for demos and evals: past orders, delivered, made through the real domain.

Every order goes through the same path as a user's: ``cart.add_item`` (all guardrails),
``checkout.preview_order``, ``checkout.place_order`` with that confirmation id, then the
simulator's ``orders.advance_due`` until it's delivered. Only the timestamps are in the past,
so the history is exactly what the user could have ordered then.

    python -m core.seed.history --email you@example.com --basket D2114:2,D2115:1
    python -m core.seed.history --email you@example.com --basket D2114:1 --basket D2720:2 --times 3

Each ``--basket`` is delivered ``--times`` times (default 2, enough to make it a usual), one
per day before today, at ``--at`` IST (default 12:30, when most restaurants are open).
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from collections.abc import Sequence
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.config import Settings, get_settings
from core.db.models import Order, User
from core.domain import cart, checkout, orders
from core.domain.clock import IST
from core.domain.eta import DeliveryParams
from core.domain.pricing import PricingParams


def delivery_params(s: Settings) -> DeliveryParams:
    return DeliveryParams(
        road_factor=s.road_factor,
        speed_kmph=s.city_speed_kmph,
        pickup_buffer_min=s.pickup_buffer_min,
        max_delivery_km=s.max_delivery_km,
    )


def pricing_params(s: Settings) -> PricingParams:
    return PricingParams(
        gst_percent=s.gst_percent,
        delivery_fee_paise=s.delivery_fee_paise,
        high_value_threshold_paise=s.high_value_threshold_paise,
    )


def parse_basket(text: str) -> dict[str, int]:
    """'D2114:2,D2115' -> {'D2114': 2, 'D2115': 1}."""
    out: dict[str, int] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        dish, _, qty = part.partition(":")
        out[dish.strip().upper()] = int(qty) if qty else 1
    if not out:
        raise ValueError(f"empty basket {text!r}")
    return out


async def deliver_past_order(
    session: AsyncSession, user: User, items: dict[str, int], *, at: datetime, settings: Settings
) -> Order:
    """Order ``items`` as ``user`` at ``at`` and deliver it. Commits."""
    ctx = cart.CartContext(now=at, delivery=delivery_params(settings), pricing=pricing_params(settings))
    await cart.clear(session, user, ctx)
    for dish_id, qty in items.items():
        await cart.add_item(session, user, ctx, dish_id=dish_id, qty=qty)
    preview = await checkout.preview_order(session, user, ctx, ttl=timedelta(minutes=5))
    order = await checkout.place_order(
        session,
        user,
        ctx,
        confirmation_id=preview.confirmation_id,
        high_value_ack=True,  # a past order the user approved (history is seeded, not chatted)
        budget_ack=True,
        sim_speed=1.0,
    )
    # Deliver this order only. (place_order commits, so a running simulator may already hold
    # the row: wait for its lock rather than skip it, then do whatever steps are left.)
    locked = (
        await session.execute(
            select(Order)
            .where(Order.id == order.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    orders.advance_order(locked, at + timedelta(hours=3))
    await cart.clear(session, user, ctx)
    await session.commit()
    if locked.status != orders.OrderStatus.DELIVERED.value:  # pragma: no cover - a schedule bug
        raise RuntimeError(f"order {locked.id} is {locked.status}, not delivered")
    return locked


async def seed_history(
    sessionmaker: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    baskets: Sequence[dict[str, int]],
    *,
    now: datetime,
    settings: Settings,
    times: int = 2,
    at: time = time(12, 30),
) -> list[uuid.UUID]:
    """Deliver each basket ``times`` times, on successive days before ``now``, at ``at`` IST.
    Returns the new order ids (oldest last)."""
    today = now.astimezone(IST).date()
    ids: list[uuid.UUID] = []
    day = 1
    async with sessionmaker() as session:
        user = await session.get(User, user_id)
        if user is None:
            raise LookupError(f"no user {user_id}")
        for basket in baskets:
            for _ in range(times):
                when = datetime.combine(today - timedelta(days=day), at, tzinfo=IST)
                ids.append((await deliver_past_order(session, user, basket, at=when, settings=settings)).id)
                day += 1
    return ids


async def _main(args: argparse.Namespace) -> None:
    from core.db.session import make_engine, make_sessionmaker
    from core.domain.clock import SystemClock

    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        sm = make_sessionmaker(engine)
        async with sm() as s:
            user_id = await s.scalar(select(User.id).where(User.email == args.email.strip().lower()))
        if user_id is None:
            raise SystemExit(f"no user with email {args.email!r}; sign up in the web app first")
        hh, mm = (int(x) for x in args.at.split(":"))
        ids = await seed_history(
            sm,
            user_id,
            [parse_basket(b) for b in args.basket],
            now=SystemClock().now(),
            settings=settings,
            times=args.times,
            at=time(hh, mm),
        )
        print(f"delivered {len(ids)} past orders for {args.email}")
    finally:
        await engine.dispose()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--email", required=True, help="an existing user (sign up in the web app first)")
    ap.add_argument("--basket", action="append", required=True, help="dish ids, e.g. D2114:2,D2115:1")
    ap.add_argument("--times", type=int, default=2, help="deliveries per basket (2 makes a usual)")
    ap.add_argument("--at", default="12:30", help="IST time of day for the past orders")
    asyncio.run(_main(ap.parse_args()))


if __name__ == "__main__":
    main()
