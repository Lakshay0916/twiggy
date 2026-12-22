"""Order lifecycle: one transition table, a schedule derived from the ETA, track and cancel.

    PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
    PLACED | ACCEPTED -> CANCELLED (by the user)

``transition`` is the only function that changes an order's status; illegal moves raise.
At placement each order gets a schedule (status -> due time):

    ACCEPTED          placed + 1 min
    PREPARING         placed + 2 min
    OUT_FOR_DELIVERY  placed + max(prep + pickup buffer, 3 min)
    DELIVERED         out for delivery + travel time

so it is delivered ``eta_min`` after placement (or 3 min + travel when prep is shorter
than the accept/prepare steps). ``sim_speed`` divides every duration, for demos and evals.
The simulator (``core/simulator/lifecycle.py``) calls ``advance_due`` on a timer.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Order, OrderEvent, Restaurant, User
from core.domain.errors import DomainError, ErrorCode


class OrderStatus(StrEnum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


FORWARD: tuple[OrderStatus, ...] = (
    OrderStatus.PLACED,
    OrderStatus.ACCEPTED,
    OrderStatus.PREPARING,
    OrderStatus.OUT_FOR_DELIVERY,
    OrderStatus.DELIVERED,
)
ALLOWED: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PLACED: frozenset({OrderStatus.ACCEPTED, OrderStatus.CANCELLED}),
    OrderStatus.ACCEPTED: frozenset({OrderStatus.PREPARING, OrderStatus.CANCELLED}),
    OrderStatus.PREPARING: frozenset({OrderStatus.OUT_FOR_DELIVERY}),
    OrderStatus.OUT_FOR_DELIVERY: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}
CANCELLABLE = frozenset({OrderStatus.PLACED, OrderStatus.ACCEPTED})
TERMINAL = frozenset({OrderStatus.DELIVERED, OrderStatus.CANCELLED})

ACCEPT_AFTER = timedelta(minutes=1)
PREPARE_AFTER = timedelta(minutes=2)
MIN_PICKUP_AFTER = timedelta(minutes=3)


class IllegalTransition(DomainError):
    def __init__(self, current: OrderStatus, target: OrderStatus) -> None:
        super().__init__(ErrorCode.CONFLICT, f"an order can't go from {current} to {target}")


def check_transition(current: OrderStatus, target: OrderStatus) -> None:
    if target not in ALLOWED[current]:
        raise IllegalTransition(current, target)


def next_status(current: OrderStatus) -> OrderStatus | None:
    if current in TERMINAL:
        return None
    return FORWARD[FORWARD.index(current) + 1]


def build_schedule(
    placed_at: datetime, *, prep_min: int, pickup_buffer_min: int, travel_min: int, speed: float
) -> dict[OrderStatus, datetime]:
    if speed <= 0:
        raise ValueError("sim speed must be positive")

    def at(delta: timedelta) -> datetime:
        return placed_at + delta / speed

    pickup = max(timedelta(minutes=prep_min + pickup_buffer_min), MIN_PICKUP_AFTER)
    return {
        OrderStatus.ACCEPTED: at(ACCEPT_AFTER),
        OrderStatus.PREPARING: at(PREPARE_AFTER),
        OrderStatus.OUT_FOR_DELIVERY: at(pickup),
        OrderStatus.DELIVERED: at(pickup + timedelta(minutes=travel_min)),
    }


def _due(order: Order, status: OrderStatus) -> datetime | None:
    raw = order.schedule.get(status.value)
    return datetime.fromisoformat(raw) if raw else None


def transition(order: Order, target: OrderStatus, *, at: datetime, note: str = "") -> OrderEvent:
    """Move ``order`` to ``target`` (validated) and record the event."""
    check_transition(OrderStatus(order.status), target)
    order.status = target.value
    order.updated_at = at
    nxt = next_status(target)
    order.next_status_at = _due(order, nxt) if nxt else None
    event = OrderEvent(status=target.value, at=at, note=note)
    order.events.append(event)
    return event


@dataclass(frozen=True)
class StatusChange:
    order_id: uuid.UUID
    user_id: uuid.UUID
    status: OrderStatus
    at: datetime


async def advance_due(session: AsyncSession, now: datetime, *, limit: int = 200) -> list[StatusChange]:
    """Advance every order whose next step is due, possibly several steps each. Each event is
    stamped with its scheduled time. Rows are locked with SKIP LOCKED, so several app
    instances (or a concurrent cancel) never double-advance an order."""
    rows = await session.execute(
        select(Order)
        .where(Order.next_status_at.is_not(None), Order.next_status_at <= now)
        .order_by(Order.next_status_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    changes: list[StatusChange] = []
    for order in rows.scalars():
        changes += advance_order(order, now)
    await session.flush()
    return changes


def advance_order(order: Order, now: datetime) -> list[StatusChange]:
    """Every step of one (locked) order that is due by ``now``, stamped with its due time."""
    changes: list[StatusChange] = []
    while order.next_status_at is not None and order.next_status_at <= now:
        target = next_status(OrderStatus(order.status))
        if target is None:  # pragma: no cover - terminal orders have no next_status_at
            order.next_status_at = None
            break
        at = order.next_status_at
        transition(order, target, at=at)
        changes.append(StatusChange(order.id, order.user_id, target, at))
    return changes


# ------------------------------------------------------------------ user actions


async def get_order(
    session: AsyncSession, user: User, order_id: str | uuid.UUID, *, lock: bool = False
) -> Order:
    """The user's order. Someone else's order looks exactly like a missing one (404)."""
    try:
        oid = order_id if isinstance(order_id, uuid.UUID) else uuid.UUID(str(order_id).strip())
    except ValueError:
        raise DomainError(ErrorCode.NOT_FOUND, f"no order {order_id!r}") from None
    stmt = (
        select(Order)
        .where(Order.id == oid, Order.user_id == user.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    order = (await session.execute(stmt)).scalar_one_or_none()
    if order is None:
        raise DomainError(
            ErrorCode.NOT_FOUND, f"no order {order_id!r}", "Use an order_id returned by place_order."
        )
    return order


async def cancel_order(
    session: AsyncSession, user: User, order_id: str | uuid.UUID, *, now: datetime
) -> Order:
    order = await get_order(session, user, order_id, lock=True)
    status = OrderStatus(order.status)
    if status not in CANCELLABLE:
        raise DomainError(
            ErrorCode.CANCEL_NOT_ALLOWED,
            f"this order is {status.value.lower().replace('_', ' ')} and can no longer be cancelled",
            "Orders can be cancelled only before the restaurant starts preparing them.",
        )
    transition(order, OrderStatus.CANCELLED, at=now, note="cancelled by the user")
    await session.flush()
    return order


@dataclass(frozen=True)
class TrackView:
    order: Order
    restaurant_name: str
    status: OrderStatus
    estimated_delivery_at: datetime | None
    eta_remaining_min: int | None
    cancellable: bool
    timeline: list[tuple[OrderStatus, datetime, str]] = field(default_factory=list)


async def track_order(
    session: AsyncSession, user: User, order_id: str | uuid.UUID, *, now: datetime
) -> TrackView:
    order = await get_order(session, user, order_id)
    return await track_view(session, order, now=now)


async def track_view(session: AsyncSession, order: Order, *, now: datetime) -> TrackView:
    status = OrderStatus(order.status)
    delivered_at = _due(order, OrderStatus.DELIVERED)
    remaining: int | None = None
    if status not in TERMINAL and delivered_at is not None:
        # in simulated minutes, so it counts down from eta_min whatever the sim speed
        remaining = max(0, math.ceil((delivered_at - now).total_seconds() * order.sim_speed / 60))
    restaurant = await session.get(Restaurant, order.restaurant_id)
    return TrackView(
        order=order,
        restaurant_name=restaurant.name if restaurant else order.restaurant_id,
        status=status,
        estimated_delivery_at=None if status is OrderStatus.CANCELLED else delivered_at,
        eta_remaining_min=remaining,
        cancellable=status in CANCELLABLE,
        timeline=[(OrderStatus(e.status), e.at, e.note) for e in order.events],
    )


async def list_orders(session: AsyncSession, user: User, *, limit: int = 20) -> list[Order]:
    rows = await session.execute(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)
    )
    return list(rows.scalars())
