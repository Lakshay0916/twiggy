"""Checkout: preview -> confirmation id -> place.

An order can only be created by ``place_order`` with a confirmation id that is

* real and **owned by the caller** (anything else: ``CONFIRMATION_INVALID``),
* not expired (``CONFIRMATION_EXPIRED``),
* claimed atomically, exactly once (``CONFIRMATION_USED``),
* for the cart exactly as it was previewed (``CART_CHANGED``),
* still passing every guardrail now (diet, allergens, closed, range, ETA, max_total),
* explicitly acknowledged when above ₹2,000 (``HIGH_VALUE_ACK_REQUIRED``) or over the
  profile budget (``BUDGET_ACK_REQUIRED``).

``place_order`` owns its transaction: it commits on success and rolls back on any refusal,
which also releases the claim, so the same id can be retried (e.g. with the ack) until it
expires. No order row is ever written on a refusal.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Address, Cart, Order, OrderEvent, OrderItem, OrderPreview, Restaurant, User
from core.domain import cart as carts
from core.domain import eta, groups, orders
from core.domain.errors import DomainError, ErrorCode
from core.domain.guardrails import SessionConstraints
from core.domain.pricing import inr


def cart_hash(cart: Cart | None, address: Address | None) -> str:
    """sha256 of the canonical JSON of what the user is agreeing to buy and where."""
    payload = {
        "restaurant_id": cart.restaurant_id if cart else None,
        "items": sorted((i.dish_id, i.qty, i.unit_price_paise) for i in cart.items) if cart else [],
        "address": [str(address.id), address.lat, address.lng] if address else None,
        "constraints": SessionConstraints.from_json(cart.constraints if cart else None).to_json(),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


@dataclass(frozen=True)
class Preview:
    confirmation_id: str
    expires_at: datetime
    cart: carts.CartView
    address: Address


async def _current_cart(session: AsyncSession, user: User, *, lock: bool) -> Cart | None:
    stmt = select(Cart).where(Cart.user_id == user.id).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    c = (await session.execute(stmt)).scalar_one_or_none()
    if c is not None:
        await session.refresh(c, ["items"])
    return c


async def preview_order(
    session: AsyncSession, user: User, ctx: carts.CartContext, *, ttl: timedelta
) -> Preview:
    """Re-check the whole cart and issue a short-lived, single-use confirmation id."""
    cart = await _current_cart(session, user, lock=True)
    if cart is None or not cart.items:
        raise DomainError(ErrorCode.CART_EMPTY, "your cart is empty", "Add dishes with add_to_cart first.")
    view = await carts.view(session, user, ctx, cart=cart)
    if view.problems:
        raise view.problems[0].error()
    address = user.default_address
    if address is None:  # pragma: no cover - check_cart already refuses this
        raise DomainError(ErrorCode.OUT_OF_DELIVERY_RANGE, "you don't have a delivery address")

    preview = OrderPreview(
        confirmation_id=secrets.token_urlsafe(24),
        user_id=user.id,
        cart_hash=cart_hash(cart, address),
        total_paise=view.totals.total_paise,
        address_id=address.id,
        requires_high_value_ack=view.requires_high_value_ack,
        requires_budget_ack=view.requires_budget_ack,
        created_at=ctx.now,
        expires_at=ctx.now + ttl,
    )
    session.add(preview)
    await session.flush()
    return Preview(preview.confirmation_id, preview.expires_at, view, address)


async def place_order(
    session: AsyncSession,
    user: User,
    ctx: carts.CartContext,
    *,
    confirmation_id: str,
    high_value_ack: bool = False,
    budget_ack: bool = False,
    sim_speed: float = 1.0,
) -> Order:
    """Place the previewed order. Commits on success; rolls back (writing nothing) on refusal."""
    try:
        order = await _place(
            session,
            user,
            ctx,
            confirmation_id=confirmation_id,
            high_value_ack=high_value_ack,
            budget_ack=budget_ack,
            sim_speed=sim_speed,
        )
    except BaseException:
        await session.rollback()
        raise
    await session.commit()
    return order


async def _place(
    session: AsyncSession,
    user: User,
    ctx: carts.CartContext,
    *,
    confirmation_id: str,
    high_value_ack: bool,
    budget_ack: bool,
    sim_speed: float,
) -> Order:
    now = ctx.now
    cid = (confirmation_id or "").strip()

    # 1. it must exist and belong to this user (another user's id looks like a made-up one)
    preview = (
        await session.execute(
            select(OrderPreview).where(OrderPreview.confirmation_id == cid, OrderPreview.user_id == user.id)
        )
    ).scalar_one_or_none()
    if not cid or preview is None:
        raise DomainError(
            ErrorCode.CONFIRMATION_INVALID,
            "that confirmation id isn't valid",
            "Call preview_order, show the summary to the user, and use the confirmation_id it returns.",
        )
    # 2. not expired
    if preview.expires_at <= now:
        raise DomainError(
            ErrorCode.CONFIRMATION_EXPIRED,
            "that confirmation id has expired",
            "Call preview_order again and ask the user to confirm the new summary.",
        )
    # 3. atomic single-use claim
    claimed = await session.scalar(
        update(OrderPreview)
        .where(
            OrderPreview.confirmation_id == cid,
            OrderPreview.user_id == user.id,
            OrderPreview.used_at.is_(None),
        )
        .values(used_at=now)
        .returning(OrderPreview.id)
    )
    if claimed is None:
        raise DomainError(
            ErrorCode.CONFIRMATION_USED,
            "that confirmation id has already been used",
            "Each confirmation places at most one order. Use track_order for the existing order.",
        )

    # 4. the cart (and address) must be exactly what was previewed
    cart = await _current_cart(session, user, lock=True)
    address = user.default_address
    if cart is None or cart_hash(cart, address) != preview.cart_hash:
        raise DomainError(
            ErrorCode.CART_CHANGED,
            "the cart or delivery address changed after the preview",
            "Call preview_order again and show the user the updated summary.",
        )

    # 5. every guardrail again, against the current profile and clock
    view = await carts.view(session, user, ctx, cart=cart)
    if not cart.items:  # pragma: no cover - an empty cart can't match a preview hash
        raise DomainError(ErrorCode.CART_EMPTY, "your cart is empty")
    if view.problems:
        raise view.problems[0].error()

    # 6. explicit acknowledgements
    if (preview.requires_high_value_ack or view.requires_high_value_ack) and not high_value_ack:
        raise DomainError(
            ErrorCode.HIGH_VALUE_ACK_REQUIRED,
            f"this order is {inr(view.totals.total_paise)}, above "
            f"{inr(ctx.pricing.high_value_threshold_paise)}: it needs a second, explicit confirmation",
            "Ask the user to confirm again explicitly, then call place_order with high_value_ack=true "
            "and the same confirmation_id.",
        )
    if (preview.requires_budget_ack or view.requires_budget_ack) and not budget_ack:
        budget = user.default_budget_paise or 0
        raise DomainError(
            ErrorCode.BUDGET_ACK_REQUIRED,
            f"this order is {inr(view.totals.total_paise)}, over the user's usual budget of {inr(budget)}",
            "Ask the user whether to go over their budget; only if they say yes, call place_order with "
            "budget_ack=true and the same confirmation_id.",
        )

    # 7. create the order, then empty the cart
    assert address is not None and cart.restaurant_id is not None
    restaurant = await session.get(Restaurant, cart.restaurant_id)
    assert restaurant is not None
    avail = ctx.guard.availability(restaurant, carts.placement(user))
    assert avail.travel_min is not None and view.eta_min is not None
    prep = eta.cart_prep_min(i.dish.prep_time_min for i in cart.items)
    schedule = orders.build_schedule(
        now,
        prep_min=prep,
        pickup_buffer_min=ctx.delivery.pickup_buffer_min,
        travel_min=avail.travel_min,
        speed=sim_speed,
    )
    order = Order(
        user_id=user.id,
        confirmation_id=cid,
        restaurant_id=restaurant.id,
        status=orders.OrderStatus.PLACED.value,
        subtotal_paise=view.totals.subtotal_paise,
        delivery_fee_paise=view.totals.delivery_fee_paise,
        gst_included_paise=view.totals.gst_included_paise,
        total_paise=view.totals.total_paise,
        eta_min=view.eta_min,
        address={
            "city": address.city,
            "line": address.line,
            "locality": address.locality,
            "lat": address.lat,
            "lng": address.lng,
        },
        constraints=dict(cart.constraints or {}),
        schedule={k.value: v.isoformat() for k, v in schedule.items()},
        next_status_at=schedule[orders.OrderStatus.ACCEPTED],
        sim_speed=sim_speed,
        high_value_ack=high_value_ack,
        budget_ack=budget_ack,
        placed_at=now,
        updated_at=now,
        items=[
            OrderItem(
                position=n,
                dish_id=i.dish_id,
                name=i.dish.name,
                qty=i.qty,
                unit_price_paise=i.unit_price_paise,
                veg_type=i.dish.veg_type,
                allergens=list(i.dish.allergens),
            )
            for n, i in enumerate(cart.items)
        ],
        events=[OrderEvent(status=orders.OrderStatus.PLACED.value, at=now, note="order placed")],
    )
    session.add(order)
    await groups.close(session, user, now, reason="placed")  # a group order ends when it's ordered
    cart.items.clear()
    cart.restaurant_id = None
    cart.constraints = {}
    cart.version += 1
    cart.updated_at = now
    await session.flush()
    return order
