"""The cart: one per user, always owned by the authenticated user, never addressed by id.

Every change that could make the cart less safe (adding, raising a quantity, tightening
constraints) builds the *prospective* cart and runs ``GuardrailService.check_cart`` on it
before anything is written. The first problem is raised and nothing changes. So a cart can
never hold a dish that breaks its owner's diet or allergens, go over a ``max_total``, or mix
restaurants, whoever is calling. Removing items or lowering quantities is always allowed.

The cart row is locked (``SELECT ... FOR UPDATE``) for the whole change, so concurrent
calls from the same user are serialised. Functions flush; the adapter commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Cart, CartItem, Dish, GroupOrder, Restaurant, User
from core.domain import eta
from core.domain.catalog import user_location
from core.domain.errors import DomainError, ErrorCode
from core.domain.guardrails import (
    Availability,
    BudgetStatus,
    GuardrailService,
    Placement,
    Problem,
    Rules,
    SessionConstraints,
)
from core.domain.pricing import PricingParams, Totals, price

MIN_QTY, MAX_QTY = 1, 20


@dataclass(frozen=True)
class CartContext:
    """Everything a cart operation needs besides the session and user."""

    now: datetime
    delivery: eta.DeliveryParams
    pricing: PricingParams

    @property
    def guard(self) -> GuardrailService:
        return GuardrailService(self.delivery, self.pricing, self.now)


# ------------------------------------------------------------------------ views


@dataclass(frozen=True)
class CartLine:
    dish_id: str
    name: str
    qty: int
    unit_price_paise: int
    line_total_paise: int
    veg_type: str
    allergens: list[str]
    spice_level: int
    prep_time_min: int
    problem: str | None = None  # an ErrorCode when this item is no longer allowed
    added_by: str | None = None  # a friend's display name in a group order; None = the owner
    added_by_id: str | None = None


@dataclass(frozen=True)
class CartRestaurant:
    id: str
    name: str
    open_now: bool
    opens_at: str | None
    deliverable: bool
    distance_km: float | None


@dataclass(frozen=True)
class CartView:
    restaurant: CartRestaurant | None
    lines: list[CartLine]
    totals: Totals
    eta_min: int | None
    constraints: SessionConstraints
    rules: Rules
    budget_status: BudgetStatus
    profile_budget_paise: int | None
    requires_high_value_ack: bool
    requires_budget_ack: bool
    can_checkout: bool
    version: int
    warnings: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)  # why it can't be ordered as-is

    @property
    def item_count(self) -> int:
        return sum(line.qty for line in self.lines)


# ---------------------------------------------------------------------- helpers


def _invalid(message: str, suggestion: str | None = None) -> DomainError:
    return DomainError(ErrorCode.VALIDATION_ERROR, message, suggestion)


def _check_qty(qty: int, *, allow_zero: bool = False) -> None:
    lo = 0 if allow_zero else MIN_QTY
    if not lo <= qty <= MAX_QTY:
        raise _invalid(f"quantity must be between {lo} and {MAX_QTY}")


def display_name(user: User) -> str:
    """How group members see each other: the email's name part, never the whole address."""
    return user.email.split("@", 1)[0]


async def open_group(session: AsyncSession, owner: User, now: datetime) -> GroupOrder | None:
    """The owner's group order that friends can still add to (not closed, not expired)."""
    group: GroupOrder | None = await session.scalar(
        select(GroupOrder).where(
            GroupOrder.owner_id == owner.id, GroupOrder.closed_at.is_(None), GroupOrder.expires_at > now
        )
    )
    return group


def placement(user: User) -> Placement | None:
    loc = user_location(user)
    return Placement(loc.city, loc.point) if loc else None


async def _load_cart(session: AsyncSession, user: User, *, lock: bool) -> Cart | None:
    stmt = select(Cart).where(Cart.user_id == user.id).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def locked_cart(session: AsyncSession, user: User, now: datetime) -> Cart:
    """The user's cart, created if missing, locked until the transaction ends."""
    await session.execute(
        insert(Cart)
        .values(user_id=user.id, constraints={}, version=0, updated_at=now)
        .on_conflict_do_nothing(index_elements=[Cart.user_id])
    )
    cart = await _load_cart(session, user, lock=True)
    if cart is None:  # pragma: no cover - the insert above guarantees a row
        raise RuntimeError("cart vanished")
    await session.refresh(cart, ["items"])
    return cart


async def _get_dish(session: AsyncSession, dish_id: str) -> Dish:
    dish = await session.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise DomainError(
            ErrorCode.NOT_FOUND, f"no dish with id {dish_id!r}", "Use a dish id from get_menu, e.g. 'D0001'"
        )
    return dish


async def _get_restaurant(session: AsyncSession, restaurant_id: str) -> Restaurant:
    r = await session.get(Restaurant, restaurant_id)
    if r is None:  # pragma: no cover - FK guarantees it
        raise DomainError(ErrorCode.NOT_FOUND, f"no restaurant {restaurant_id!r}")
    return r


def _rules(user: User, constraints: SessionConstraints) -> Rules:
    return constraints.rules(profile_diet=user.diet, profile_allergens=user.allergens)


def _verify(
    ctx: CartContext,
    user: User,
    *,
    constraints: SessionConstraints,
    restaurant: Restaurant,
    lines: Sequence[tuple[Dish, int, int]],
    new_dish_id: str | None,
) -> None:
    """Raise the first guardrail problem of a prospective cart (dish, qty, unit price)."""
    totals = price(((unit, qty) for _, qty, unit in lines), ctx.pricing)
    check = ctx.guard.check_cart(
        rules=_rules(user, constraints),
        constraints=constraints,
        restaurant=restaurant,
        lines=[(d, q) for d, q, _ in lines],
        totals=totals,
        where=placement(user),
        profile_budget_paise=user.default_budget_paise,
    )
    if not check.problems:
        return
    problem = check.problems[0]
    if problem.dish_id is not None and problem.dish_id != new_dish_id:
        # an item already in the cart conflicts with a constraint added just now
        raise DomainError(
            problem.code,
            f"your cart already has an item that breaks this: {problem.message}",
            f"Remove {problem.dish_id} from the cart first, or clear the cart.",
        )
    raise problem.error()


def _touch(cart: Cart, now: datetime) -> None:
    cart.version += 1
    cart.updated_at = now


# ------------------------------------------------------------------- operations


async def add_item(
    session: AsyncSession,
    user: User,
    ctx: CartContext,
    *,
    dish_id: str,
    qty: int = 1,
    constraints: SessionConstraints | None = None,
    replace_cart: bool = False,
    added_by: User | None = None,
) -> CartView:
    """Add ``qty`` of a dish (adding to any quantity already in the cart).

    ``constraints`` are merged into the cart's and can only tighten them.
    ``replace_cart`` empties the cart (and its constraints) first, which is how to switch
    restaurants.
    ``added_by`` is a friend adding to ``user``'s group order (``core.domain.groups``, which
    has already checked the friend's own diet and allergens). The owner's rules below apply
    to every item either way.
    """
    _check_qty(qty)
    friend = added_by if added_by is not None and added_by.id != user.id else None
    if friend is not None and (replace_cart or constraints is not None):  # pragma: no cover - groups.py
        raise RuntimeError("a friend can't replace the cart or change its limits")
    dish = await _get_dish(session, dish_id)
    if not dish.available:
        raise DomainError(ErrorCode.CONFLICT, f"{dish.name} is not available right now", "Pick another dish.")
    restaurant = await _get_restaurant(session, dish.restaurant_id)
    cart = await locked_cart(session, user, ctx.now)
    group = await open_group(session, user, ctx.now)
    if group is not None and restaurant.id != group.restaurant_id:
        raise DomainError(
            ErrorCode.CART_RESTAURANT_MISMATCH,
            f"your group order is from {group.restaurant_id}; {dish.name} is from "
            f"{restaurant.name} ({restaurant.id})",
            "Pick a dish from the group's restaurant, or end the group order first.",
        )

    existing = [] if replace_cart else list(cart.items)
    base = SessionConstraints() if replace_cart else SessionConstraints.from_json(cart.constraints)
    merged = base.tighten(constraints or SessionConstraints())

    if existing and cart.restaurant_id and cart.restaurant_id != restaurant.id:
        current = await _get_restaurant(session, cart.restaurant_id)
        raise DomainError(
            ErrorCode.CART_RESTAURANT_MISMATCH,
            f"your cart has items from {current.name} ({current.id}); {dish.name} is from "
            f"{restaurant.name} ({restaurant.id})",
            "Ask the user whether to start a new cart, then call again with replace_cart=true.",
        )

    prospective: list[tuple[Dish, int, int]] = []
    found = False
    for item in existing:
        if item.dish_id == dish.id:
            if friend is not None and item.added_by_id != friend.id:
                who = display_name(item.added_by) if item.added_by else "the owner"
                raise DomainError(
                    ErrorCode.CONFLICT,
                    f"{dish.name} is already in the group cart (added by {who})",
                    f"Ask {who} or the owner to change its quantity, or pick another dish.",
                )
            found = True
            new_qty = item.qty + qty
            if new_qty > MAX_QTY:
                raise _invalid(f"at most {MAX_QTY} of one dish per order (you'd have {new_qty})")
            prospective.append((item.dish, new_qty, dish.price_paise))
        else:
            prospective.append((item.dish, item.qty, item.unit_price_paise))
    if not found:
        prospective.append((dish, qty, dish.price_paise))

    _verify(ctx, user, constraints=merged, restaurant=restaurant, lines=prospective, new_dish_id=dish.id)

    if replace_cart:
        cart.items.clear()
        await session.flush()  # delete the old rows before inserting (the same dish may come back)
    cart.restaurant_id = restaurant.id
    cart.constraints = merged.to_json()
    for item in cart.items:
        if item.dish_id == dish.id:
            item.qty += qty
            item.unit_price_paise = dish.price_paise
            break
    else:
        cart.items.append(
            CartItem(
                dish_id=dish.id,
                dish=dish,
                qty=qty,
                unit_price_paise=dish.price_paise,
                added_at=ctx.now,
                added_by_id=friend.id if friend else None,
                added_by=friend,
            )
        )
    _touch(cart, ctx.now)
    await session.flush()
    return await view(session, user, ctx, cart=cart)


async def update_item_qty(
    session: AsyncSession, user: User, ctx: CartContext, *, dish_id: str, qty: int
) -> CartView:
    """Set an item's quantity. 0 removes it. Raising a quantity is re-checked in full."""
    _check_qty(qty, allow_zero=True)
    cart = await locked_cart(session, user, ctx.now)
    item = _find(cart, dish_id)
    if qty == 0:
        return await remove_item(session, user, ctx, dish_id=dish_id)
    if qty > item.qty:
        restaurant = await _get_restaurant(session, cart.restaurant_id or item.dish.restaurant_id)
        prospective = [(i.dish, qty if i is item else i.qty, i.unit_price_paise) for i in cart.items]
        _verify(
            ctx,
            user,
            constraints=SessionConstraints.from_json(cart.constraints),
            restaurant=restaurant,
            lines=prospective,
            new_dish_id=item.dish_id,
        )
    item.qty = qty
    _touch(cart, ctx.now)
    await session.flush()
    return await view(session, user, ctx, cart=cart)


async def remove_item(session: AsyncSession, user: User, ctx: CartContext, *, dish_id: str) -> CartView:
    cart = await locked_cart(session, user, ctx.now)
    item = _find(cart, dish_id)
    cart.items.remove(item)
    if not cart.items:
        cart.restaurant_id = None  # constraints stay until the cart is cleared
    _touch(cart, ctx.now)
    await session.flush()
    return await view(session, user, ctx, cart=cart)


async def clear(session: AsyncSession, user: User, ctx: CartContext) -> CartView:
    """Empty the cart and drop its request constraints (profile rules always remain)."""
    cart = await locked_cart(session, user, ctx.now)
    cart.items.clear()
    cart.restaurant_id = None
    cart.constraints = {}
    _touch(cart, ctx.now)
    await session.flush()
    return await view(session, user, ctx, cart=cart)


def _find(cart: Cart, dish_id: str) -> CartItem:
    key = dish_id.strip().upper()
    for item in cart.items:
        if item.dish_id == key:
            return item
    raise DomainError(
        ErrorCode.NOT_FOUND, f"{dish_id!r} is not in your cart", "Call view_cart to see your items."
    )


# ------------------------------------------------------------------------- view


async def view(session: AsyncSession, user: User, ctx: CartContext, *, cart: Cart | None = None) -> CartView:
    """The cart with totals, ETA, budget status and a fresh guardrail check of every item."""
    if cart is None:
        cart = await _load_cart(session, user, lock=False)
    constraints = SessionConstraints.from_json(cart.constraints if cart else None)
    rules = _rules(user, constraints)
    items = list(cart.items) if cart else []
    restaurant = await _get_restaurant(session, cart.restaurant_id) if cart and cart.restaurant_id else None
    where = placement(user)
    totals = price(((i.unit_price_paise, i.qty) for i in items), ctx.pricing)
    check = ctx.guard.check_cart(
        rules=rules,
        constraints=constraints,
        restaurant=restaurant,
        lines=[(i.dish, i.qty) for i in items],
        totals=totals,
        where=where,
        profile_budget_paise=user.default_budget_paise,
    )
    by_dish = {p.dish_id: p.code.value for p in check.problems if p.dish_id}
    lines = [
        CartLine(
            dish_id=i.dish_id,
            name=i.dish.name,
            qty=i.qty,
            unit_price_paise=i.unit_price_paise,
            line_total_paise=i.unit_price_paise * i.qty,
            veg_type=i.dish.veg_type,
            allergens=list(i.dish.allergens),
            spice_level=i.dish.spice_level,
            prep_time_min=i.dish.prep_time_min,
            problem=by_dish.get(i.dish_id),
            added_by=display_name(i.added_by) if i.added_by else None,
            added_by_id=str(i.added_by_id) if i.added_by_id else None,
        )
        for i in items
    ]
    cart_restaurant = None
    if restaurant is not None:
        avail: Availability = ctx.guard.availability(restaurant, where)
        cart_restaurant = CartRestaurant(
            id=restaurant.id,
            name=restaurant.name,
            open_now=avail.open_now,
            opens_at=avail.opens_at,
            deliverable=avail.deliverable,
            distance_km=round(avail.road_km, 1) if avail.road_km is not None else None,
        )
    return CartView(
        restaurant=cart_restaurant,
        lines=lines,
        totals=totals,
        eta_min=check.eta_min,
        constraints=constraints,
        rules=rules,
        budget_status=check.budget_status,
        profile_budget_paise=user.default_budget_paise,
        requires_high_value_ack=check.requires_high_value_ack,
        requires_budget_ack=check.requires_budget_ack,
        can_checkout=bool(lines) and not check.problems,
        version=cart.version if cart else 0,
        warnings=check.warnings,
        problems=check.problems,
    )
