"""Group orders: the owner's cart, shared with friends through a signed, expiring invite link.

- The group cart **is the owner's cart**. Checkout, the confirmation id and the order are the
  owner's, unchanged: only the owner can preview and place (there is no group checkout).
- A friend's item must pass **the friend's** diet and allergens (checked here) **and** the
  owner's diet, allergens and cart limits (``cart.add_item``, the same check as every item),
  so no cart or order item ever breaks the owner's rules (Appendix B, rule 3).
- Friends see only this group: its restaurant, items (who added what), total, ETA and members.
  Never the owner's address, budget, limits, other orders, or anyone's email. A user who isn't
  in the group gets NOT_FOUND, the same as for a group that doesn't exist.
- A friend can add dishes from the group's restaurant and change or remove only their own
  items. The owner can change everything through the ordinary cart.
- The invite is an HMAC-signed token (group id + expiry). The group also stops taking items
  when it expires or closes (the owner placed it or ended it).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Dish, GroupMember, GroupOrder, Restaurant, User
from core.domain import cart as carts
from core.domain import catalog
from core.domain.errors import DomainError, ErrorCode
from core.domain.guardrails import dish_violations
from core.domain.pricing import Totals

INVITE_PURPOSE = b"twiggy-group-invite"


# ---------------------------------------------------------------------- invite


def _sig(secret: str, group_id: uuid.UUID, exp: int) -> str:
    mac = hmac.new(secret.encode(), INVITE_PURPOSE + f":{group_id.hex}:{exp}".encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(mac.digest()[:24]).decode().rstrip("=")


def make_invite(group_id: uuid.UUID, expires_at: datetime, secret: str) -> str:
    exp = int(expires_at.timestamp())
    return f"{group_id.hex}.{exp}.{_sig(secret, group_id, exp)}"


def read_invite(token: str, secret: str, now: datetime) -> uuid.UUID:
    """The group id in a genuine, unexpired invite; INVITE_INVALID or INVITE_EXPIRED otherwise."""
    try:
        gid_hex, exp_text, sig = (token or "").strip().split(".")
        group_id, exp = uuid.UUID(hex=gid_hex), int(exp_text)
    except ValueError:
        raise DomainError(ErrorCode.INVITE_INVALID, "that invite link isn't valid") from None
    if not hmac.compare_digest(sig, _sig(secret, group_id, exp)):
        raise DomainError(ErrorCode.INVITE_INVALID, "that invite link isn't valid")
    if now >= datetime.fromtimestamp(exp, UTC):
        raise DomainError(
            ErrorCode.INVITE_EXPIRED, "that invite link has expired", "Ask the owner for a new link."
        )
    return group_id


# ----------------------------------------------------------------------- views


@dataclass(frozen=True)
class GroupLine:
    dish_id: str
    name: str
    qty: int
    line_total_paise: int
    added_by: str  # a display name; "owner" lines carry the owner's
    mine: bool  # added by the user looking at the group
    problem: str | None = None


@dataclass(frozen=True)
class GroupView:
    id: uuid.UUID
    owner: str
    is_owner: bool
    status: str  # open | expired | placed | ended
    restaurant_id: str
    restaurant_name: str
    restaurant_open: bool
    expires_at: datetime
    members: list[str]
    lines: list[GroupLine]
    totals: Totals
    eta_min: int | None
    version: int
    notes: list[str] = field(default_factory=list)


def status(group: GroupOrder, now: datetime) -> str:
    if group.closed_at is not None:
        return group.closed_reason or "ended"
    return "open" if now < group.expires_at else "expired"


# ------------------------------------------------------------------- operations


async def create(
    session: AsyncSession,
    owner: User,
    ctx: carts.CartContext,
    *,
    restaurant_id: str | None,
    ttl: timedelta,
) -> GroupOrder:
    """Open a group order on the owner's cart (or return the one already open). Flushes."""
    catalog.require_location(owner)
    current = await session.scalar(
        select(GroupOrder).where(GroupOrder.owner_id == owner.id, GroupOrder.closed_at.is_(None))
    )
    if current is not None and ctx.now < current.expires_at:
        return current
    if current is not None:  # expired but never closed: close it so a new one can open
        current.closed_at, current.closed_reason = ctx.now, "expired"
        await session.flush()

    cart = await carts.locked_cart(session, owner, ctx.now)
    chosen = (restaurant_id or "").strip().upper() or cart.restaurant_id
    if not chosen:
        raise DomainError(
            ErrorCode.VALIDATION_ERROR,
            "pick a restaurant for the group order first",
            "Add a dish to your cart, or pass restaurant_id.",
        )
    restaurant = await session.get(Restaurant, chosen)
    if restaurant is None:
        raise DomainError(ErrorCode.NOT_FOUND, f"no restaurant {chosen!r}")
    if cart.items and cart.restaurant_id != restaurant.id:
        raise DomainError(
            ErrorCode.CART_RESTAURANT_MISMATCH,
            f"your cart has items from {cart.restaurant_id}, not {restaurant.name}",
            "Clear your cart first, or open the group order for the restaurant already in it.",
        )
    avail = ctx.guard.availability(restaurant, carts.placement(owner))
    if not avail.deliverable:
        raise DomainError(
            ErrorCode.OUT_OF_DELIVERY_RANGE, f"{restaurant.name} doesn't deliver to your address"
        )
    group = GroupOrder(
        owner_id=owner.id,
        owner=owner,
        restaurant_id=restaurant.id,
        created_at=ctx.now,
        expires_at=ctx.now + ttl,
    )
    session.add(group)
    await session.flush()
    return group


async def join(session: AsyncSession, user: User, token: str, *, secret: str, now: datetime) -> GroupOrder:
    """Join the group an invite points to. Flushes."""
    group_id = read_invite(token, secret, now)
    group = await session.get(GroupOrder, group_id)
    if group is None:
        raise DomainError(ErrorCode.INVITE_INVALID, "that invite link isn't valid")
    state = status(group, now)
    if state == "expired":
        raise DomainError(
            ErrorCode.INVITE_EXPIRED, "that group order has expired", "Ask the owner for a new link."
        )
    if state != "open":
        raise DomainError(ErrorCode.GROUP_CLOSED, f"that group order is closed ({state})")
    if user.id != group.owner_id:
        await session.execute(
            insert(GroupMember)
            .values(group_id=group.id, user_id=user.id, joined_at=now)
            .on_conflict_do_nothing(index_elements=[GroupMember.group_id, GroupMember.user_id])
        )
        await session.refresh(group, ["members"])
    return group


async def get_group(session: AsyncSession, user: User, group_id: str | uuid.UUID) -> GroupOrder:
    """The group, if ``user`` is its owner or a member; NOT_FOUND otherwise (no existence leak)."""
    try:
        gid = group_id if isinstance(group_id, uuid.UUID) else uuid.UUID(str(group_id))
    except ValueError:
        gid = None
    group = await session.get(GroupOrder, gid, populate_existing=True) if gid else None
    if group is None or not (group.owner_id == user.id or any(m.user_id == user.id for m in group.members)):
        raise DomainError(ErrorCode.NOT_FOUND, "no such group order", "Open the invite link again.")
    return group


async def _writable(
    session: AsyncSession, user: User, group_id: str | uuid.UUID, now: datetime
) -> GroupOrder:
    group = await get_group(session, user, group_id)
    state = status(group, now)
    if state != "open":
        raise DomainError(
            ErrorCode.GROUP_CLOSED,
            f"this group order is {state}: nothing more can be added",
            "Ask the owner to start a new one." if state == "expired" else None,
        )
    return group


async def _owner(session: AsyncSession, group: GroupOrder) -> User:
    owner = await session.get(User, group.owner_id)
    assert owner is not None  # FK
    return owner


async def add_item(
    session: AsyncSession,
    friend: User,
    ctx: carts.CartContext,
    *,
    group_id: str | uuid.UUID,
    dish_id: str,
    qty: int = 1,
) -> GroupView:
    """A member adds a dish to the owner's cart. Flushes."""
    group = await _writable(session, friend, group_id, ctx.now)
    owner = await _owner(session, group)
    dish = await session.get(Dish, dish_id.strip().upper())
    if dish is None or dish.restaurant_id != group.restaurant_id:
        raise DomainError(
            ErrorCode.NOT_FOUND,
            f"no dish {dish_id!r} at this group's restaurant",
            "Use a dish id from the group's menu.",
        )
    if friend.id != owner.id:
        # the friend's own rules first: their item, their diet and allergies
        mine = catalog.user_rules(friend)
        if problems := dish_violations(mine, dish):
            raise DomainError(
                problems[0].code,
                f"{problems[0].detail}, which doesn't fit your profile",
                "Pick a dish that fits your own diet and allergies.",
            )
        # the owner's rules: it is the owner's cart and order (named, so the friend knows why)
        theirs = catalog.user_rules(owner)
        if problems := dish_violations(theirs, dish):
            raise DomainError(
                problems[0].code,
                f"{problems[0].detail}: the group order is {carts.display_name(owner)}'s, and it "
                "has to fit their diet and allergies too",
                "Pick a dish that fits everyone's profile.",
            )
    # every guardrail of the owner's cart (limits, total cap, open, one restaurant), as always
    await carts.add_item(session, owner, ctx, dish_id=dish.id, qty=qty, added_by=friend)
    return await view(session, friend, ctx, group_id=group.id)


async def set_qty(
    session: AsyncSession,
    friend: User,
    ctx: carts.CartContext,
    *,
    group_id: str | uuid.UUID,
    dish_id: str,
    qty: int,
) -> GroupView:
    """A member changes (0 = removes) one of their own items. Flushes."""
    group = await _writable(session, friend, group_id, ctx.now)
    owner = await _owner(session, group)
    cart = await carts.locked_cart(session, owner, ctx.now)
    key = dish_id.strip().upper()
    item = next((i for i in cart.items if i.dish_id == key), None)
    if item is None:
        raise DomainError(ErrorCode.NOT_FOUND, f"{dish_id!r} isn't in the group cart")
    if friend.id != owner.id and item.added_by_id != friend.id:
        who = carts.display_name(item.added_by) if item.added_by else carts.display_name(owner)
        raise DomainError(
            ErrorCode.CONFLICT,
            f"{item.dish.name} was added by {who}: only they or the owner can change it",
            "Change your own items, or ask them.",
        )
    await carts.update_item_qty(session, owner, ctx, dish_id=key, qty=qty)
    return await view(session, friend, ctx, group_id=group.id)


async def close(session: AsyncSession, owner: User, now: datetime, *, reason: str) -> None:
    """Close the owner's open group order, if any (placed or ended). Flushes."""
    group = await session.scalar(
        select(GroupOrder).where(GroupOrder.owner_id == owner.id, GroupOrder.closed_at.is_(None))
    )
    if group is not None:
        group.closed_at, group.closed_reason = now, reason
        await session.flush()


async def end(session: AsyncSession, user: User, now: datetime, *, group_id: str | uuid.UUID) -> GroupOrder:
    """The owner ends the group order (friends' items stay in the owner's cart). Flushes."""
    group = await get_group(session, user, group_id)
    if group.owner_id != user.id:
        raise DomainError(ErrorCode.CONFLICT, "only the owner can end a group order")
    if group.closed_at is None:
        group.closed_at, group.closed_reason = now, "ended"
        await session.flush()
    return group


async def view(
    session: AsyncSession, user: User, ctx: carts.CartContext, *, group_id: str | uuid.UUID
) -> GroupView:
    """What a member (or the owner) sees of the group: never the owner's address or limits."""
    group = await get_group(session, user, group_id)
    owner = await _owner(session, group)
    restaurant = await session.get(Restaurant, group.restaurant_id)
    assert restaurant is not None  # FK
    state = status(group, ctx.now)
    owner_name = carts.display_name(owner)
    if state == "placed":  # the cart moved into the owner's order; members see only that it happened
        lines: list[GroupLine] = []
        cart_view = None
    else:
        cart_view = await carts.view(session, owner, ctx)
        lines = [
            GroupLine(
                dish_id=line.dish_id,
                name=line.name,
                qty=line.qty,
                line_total_paise=line.line_total_paise,
                added_by=line.added_by or owner_name,
                mine=(line.added_by_id == str(user.id)) or (line.added_by_id is None and user.id == owner.id),
                problem=line.problem,
            )
            for line in cart_view.lines
        ]
    avail = ctx.guard.availability(restaurant, carts.placement(owner))
    notes = {
        "open": [],
        "expired": ["This group order has expired: the owner can still order what's in it."],
        "placed": [f"{owner_name} placed the order."],
        "ended": [f"{owner_name} ended the group order."],
    }[state]
    return GroupView(
        id=group.id,
        owner=owner_name,
        is_owner=user.id == owner.id,
        status=state,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        restaurant_open=avail.open_now,
        expires_at=group.expires_at,
        members=[carts.display_name(m.user) for m in group.members],
        lines=lines,
        totals=cart_view.totals if cart_view else Totals(0, 0, 0, 0),
        eta_min=cart_view.eta_min if cart_view else None,
        version=cart_view.version if cart_view else 0,
        notes=notes,
    )


async def menu(
    session: AsyncSession, user: User, ctx: carts.CartContext, *, group_id: str | uuid.UUID
) -> catalog.Menu:
    """The group restaurant's dishes that fit **everyone**: the owner's rules (and the owner's
    address, for delivery and ETA), minus any that break this member's own diet or allergies."""
    group = await get_group(session, user, group_id)
    owner = await _owner(session, group)
    found = await catalog.get_menu(session, owner, group.restaurant_id, now=ctx.now, params=ctx.delivery)
    if user.id == owner.id:
        return found
    mine = catalog.user_rules(user)
    rows = await session.execute(select(Dish).where(Dish.restaurant_id == group.restaurant_id))
    by_id = {d.id: d for d in rows.scalars()}
    fits = [d for d in found.dishes if not dish_violations(mine, by_id[d.id])]
    return catalog.Menu(
        restaurant=found.restaurant,
        rules=mine,
        dishes=fits,
        hidden_count=found.hidden_count + len(found.dishes) - len(fits),
        notes=found.notes,
    )
