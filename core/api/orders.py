"""Checkout and orders. Thin adapter over ``core.domain.checkout`` / ``core.domain.orders``."""

from __future__ import annotations

import json
import math
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Path, Request
from sse_starlette import EventSourceResponse

from core.api.cart import cart_out
from core.api.deps import CartCtxDep, ClockDep, CurrentUser, SessionDep, SettingsDep
from core.api.schemas import (
    DeliveryAddressOut,
    OrderItemOut,
    OrderOut,
    PlaceOrderIn,
    PreviewOut,
    TimelineOut,
    inr,
    rupees,
)
from core.domain import checkout, orders
from core.simulator.lifecycle import OrderBus, order_updates

router = APIRouter(prefix="/api", tags=["orders"])

OrderId = Annotated[str, Path(min_length=1, max_length=64)]

NEXT_STEP = (
    "Show this summary to the user. Call place_order with this confirmation_id only after the user "
    "explicitly confirms. If requires_high_value_ack is true, get a second explicit yes and pass "
    "high_value_ack=true. If requires_budget_ack is true, pass budget_ack=true only if the user agrees "
    "to go over their budget."
)


def order_out(v: orders.TrackView) -> OrderOut:
    o = v.order
    return OrderOut(
        order_id=o.id,
        status=v.status.value,
        restaurant_id=o.restaurant_id,
        restaurant_name=v.restaurant_name,
        items=[
            OrderItemOut(
                dish_id=i.dish_id,
                name=i.name,
                qty=i.qty,
                unit_price=rupees(i.unit_price_paise),
                line_total=rupees(i.unit_price_paise * i.qty),
            )
            for i in o.items
        ],
        subtotal=rupees(o.subtotal_paise),
        delivery_fee=rupees(o.delivery_fee_paise),
        gst_included=rupees(o.gst_included_paise),
        total=rupees(o.total_paise),
        total_display=inr(o.total_paise),
        eta_min=o.eta_min,
        placed_at=o.placed_at,
        estimated_delivery_at=v.estimated_delivery_at,
        eta_remaining_min=v.eta_remaining_min,
        cancellable=v.cancellable,
        delivery_address=DeliveryAddressOut(
            city=o.address["city"], locality=o.address.get("locality"), line=o.address.get("line", "")
        ),
        timeline=[TimelineOut(status=s.value, at=at, note=note) for s, at, note in v.timeline],
    )


def preview_out(p: checkout.Preview, now: datetime) -> PreviewOut:
    c = cart_out(p.cart)
    assert c.restaurant is not None
    return PreviewOut(
        confirmation_id=p.confirmation_id,
        expires_at=p.expires_at,
        expires_in_sec=math.floor((p.expires_at - now).total_seconds()),
        restaurant=c.restaurant,
        items=c.items,
        subtotal=c.subtotal,
        delivery_fee=c.delivery_fee,
        gst_included=c.gst_included,
        total=c.total,
        total_display=c.total_display,
        eta_min=c.eta_min,
        delivery_address=DeliveryAddressOut(
            city=p.address.city, locality=p.address.locality, line=p.address.line
        ),
        budget_status=c.budget_status,
        requires_high_value_ack=c.requires_high_value_ack,
        requires_budget_ack=c.requires_budget_ack,
        warnings=c.warnings,
        next_step=NEXT_STEP,
    )


@router.post("/checkout/preview", response_model=PreviewOut)
async def preview_order(
    user: CurrentUser, session: SessionDep, ctx: CartCtxDep, settings: SettingsDep
) -> PreviewOut:
    p = await checkout.preview_order(session, user, ctx, ttl=timedelta(seconds=settings.preview_ttl_sec))
    await session.commit()
    return preview_out(p, ctx.now)


@router.post("/orders", response_model=OrderOut, status_code=201)
async def place_order(
    body: PlaceOrderIn,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> OrderOut:
    order = await checkout.place_order(
        session,
        user,
        ctx,
        confirmation_id=body.confirmation_id,
        high_value_ack=body.high_value_ack,
        budget_ack=body.budget_ack,
        sim_speed=settings.sim_speed,
    )
    bus: OrderBus = request.app.state.bus
    bus.publish(orders.StatusChange(order.id, user.id, orders.OrderStatus.PLACED, order.placed_at))
    return order_out(await orders.track_view(session, order, now=ctx.now))


@router.get("/orders", response_model=list[OrderOut])
async def list_orders(user: CurrentUser, session: SessionDep, clock: ClockDep) -> list[OrderOut]:
    now = clock.now()
    return [
        order_out(await orders.track_view(session, o, now=now))
        for o in await orders.list_orders(session, user)
    ]


@router.get("/orders/{order_id}", response_model=OrderOut)
async def track_order(order_id: OrderId, user: CurrentUser, session: SessionDep, clock: ClockDep) -> OrderOut:
    return order_out(await orders.track_order(session, user, order_id, now=clock.now()))


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
async def cancel_order(
    order_id: OrderId, request: Request, user: CurrentUser, session: SessionDep, clock: ClockDep
) -> OrderOut:
    now = clock.now()
    order = await orders.cancel_order(session, user, order_id, now=now)
    await session.commit()
    bus: OrderBus = request.app.state.bus
    bus.publish(orders.StatusChange(order.id, user.id, orders.OrderStatus.CANCELLED, now))
    return order_out(await orders.track_view(session, order, now=now))


@router.get("/orders/{order_id}/events")
async def order_events(
    order_id: OrderId, request: Request, user: CurrentUser, session: SessionDep, clock: ClockDep
) -> EventSourceResponse:
    """Server-sent events: the current state, then one ``status`` event per change, until the
    order is delivered or cancelled."""
    order = await orders.get_order(session, user, order_id)  # 404 before the stream starts
    await session.commit()  # no transaction held open for the stream's life (F26)

    async def events() -> AsyncIterator[dict[str, Any]]:
        async for update in order_updates(
            request.app.state.sessionmaker, request.app.state.bus, clock, user.id, order.id
        ):
            payload = order_out(update.view).model_dump(mode="json")
            yield {"event": "status", "data": json.dumps(payload)}

    return EventSourceResponse(events(), ping=15)
