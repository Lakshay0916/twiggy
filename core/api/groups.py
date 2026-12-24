"""Group-order routes. Thin adapter over ``core.domain.groups``.

There is no group checkout: the owner previews and places from their own cart
(``/api/checkout/preview``, ``/api/orders``), with the same confirmation id as any order.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Path, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sse_starlette import EventSourceResponse

from core.api.deps import CartCtxDep, CurrentUser, SessionDep, SettingsDep
from core.api.restaurants import dish_out, restaurant_out
from core.api.schemas import (
    GroupCreateIn,
    GroupItemIn,
    GroupJoinIn,
    GroupLineOut,
    GroupMenuOut,
    GroupOut,
    GroupQtyIn,
    inr,
    rupees,
)
from core.config import Settings
from core.db.models import GroupOrder, User
from core.domain import groups
from core.domain.cart import CartContext
from core.domain.errors import DomainError

router = APIRouter(prefix="/api/groups", tags=["group orders"])

GroupId = Annotated[str, Path(min_length=1, max_length=64)]
DishId = Annotated[str, Path(min_length=1, max_length=16)]


def invite_url(request: Request, settings: Settings, group: groups.GroupView) -> str | None:
    if not group.is_owner or group.status != "open":
        return None
    token = groups.make_invite(group.id, group.expires_at, settings.jwt_secret)
    base = settings.public_url.rstrip("/") or str(request.base_url).rstrip("/")
    return f"{base}/group/{token}"


def group_out(v: groups.GroupView, link: str | None = None) -> GroupOut:
    return GroupOut(
        id=str(v.id),
        owner=v.owner,
        is_owner=v.is_owner,
        status=v.status,
        restaurant_id=v.restaurant_id,
        restaurant_name=v.restaurant_name,
        restaurant_open=v.restaurant_open,
        expires_at=v.expires_at,
        members=v.members,
        items=[
            GroupLineOut(
                dish_id=line.dish_id,
                name=line.name,
                qty=line.qty,
                line_total=rupees(line.line_total_paise),
                line_total_display=inr(line.line_total_paise),
                added_by=line.added_by,
                mine=line.mine,
                problem=line.problem,
            )
            for line in v.lines
        ],
        total=rupees(v.totals.total_paise),
        total_display=inr(v.totals.total_paise),
        eta_min=v.eta_min,
        version=v.version,
        notes=v.notes,
        invite_url=link,
    )


async def _out(
    request: Request, settings: Settings, session: AsyncSession, user: User, ctx: CartContext, group_id: Any
) -> GroupOut:
    v = await groups.view(session, user, ctx, group_id=group_id)
    return group_out(v, invite_url(request, settings, v))


@router.post("", response_model=GroupOut, status_code=201)
async def create_group(
    body: GroupCreateIn,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    """Share your cart: returns the invite link. If you already have an open group, that one."""
    group = await groups.create(
        session, user, ctx, restaurant_id=body.restaurant_id, ttl=timedelta(minutes=settings.group_ttl_min)
    )
    await session.commit()
    return await _out(request, settings, session, user, ctx, group.id)


@router.get("/current", response_model=GroupOut | None)
async def current_group(
    request: Request, user: CurrentUser, session: SessionDep, ctx: CartCtxDep, settings: SettingsDep
) -> GroupOut | None:
    """Your own open group order, or null."""
    gid = await session.scalar(
        select(GroupOrder.id).where(GroupOrder.owner_id == user.id, GroupOrder.closed_at.is_(None))
    )
    return await _out(request, settings, session, user, ctx, gid) if gid else None


@router.post("/join", response_model=GroupOut)
async def join_group(
    body: GroupJoinIn,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    group = await groups.join(session, user, body.token, secret=settings.jwt_secret, now=ctx.now)
    await session.commit()
    return await _out(request, settings, session, user, ctx, group.id)


@router.get("/{group_id}", response_model=GroupOut)
async def view_group(
    group_id: GroupId,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    return await _out(request, settings, session, user, ctx, group_id)


@router.get("/{group_id}/menu", response_model=GroupMenuOut)
async def group_menu(
    group_id: GroupId, user: CurrentUser, session: SessionDep, ctx: CartCtxDep
) -> GroupMenuOut:
    """The group restaurant's dishes that fit you and the owner."""
    m = await groups.menu(session, user, ctx, group_id=group_id)
    return GroupMenuOut(
        restaurant=restaurant_out(m.restaurant),
        dishes=[dish_out(d) for d in m.dishes],
        hidden_count=m.hidden_count,
        notes=m.notes,
    )


@router.post("/{group_id}/items", response_model=GroupOut)
async def add_group_item(
    group_id: GroupId,
    body: GroupItemIn,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    v = await groups.add_item(session, user, ctx, group_id=group_id, dish_id=body.dish_id, qty=body.qty)
    await session.commit()
    return group_out(v, invite_url(request, settings, v))


@router.patch("/{group_id}/items/{dish_id}", response_model=GroupOut)
async def change_group_item(
    group_id: GroupId,
    dish_id: DishId,
    body: GroupQtyIn,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    v = await groups.set_qty(session, user, ctx, group_id=group_id, dish_id=dish_id, qty=body.qty)
    await session.commit()
    return group_out(v, invite_url(request, settings, v))


@router.delete("/{group_id}/items/{dish_id}", response_model=GroupOut)
async def remove_group_item(
    group_id: GroupId,
    dish_id: DishId,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    v = await groups.set_qty(session, user, ctx, group_id=group_id, dish_id=dish_id, qty=0)
    await session.commit()
    return group_out(v, invite_url(request, settings, v))


@router.delete("/{group_id}", response_model=GroupOut)
async def end_group(
    group_id: GroupId,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    ctx: CartCtxDep,
    settings: SettingsDep,
) -> GroupOut:
    """The owner ends the group order: friends can't add any more; the cart stays."""
    await groups.end(session, user, ctx.now, group_id=group_id)
    await session.commit()
    return await _out(request, settings, session, user, ctx, group_id)


async def group_updates(
    sessionmaker: async_sessionmaker[AsyncSession],
    ctx_for: Any,
    user_id: Any,
    group_id: Any,
    *,
    poll_sec: float,
) -> AsyncIterator[groups.GroupView]:
    """The group's view now, then again each time it changes (items, members, status), until
    it is no longer open. Polls the database, so any change counts: a friend's add, the owner's
    own cart edits (REST, MCP or Genie), the order being placed."""
    last: tuple[Any, ...] | None = None
    while True:
        async with sessionmaker() as session:
            # one snapshot for the whole read: under READ COMMITTED a commit between the view's
            # queries gave a torn view (new lines, old version) and a spurious extra event (F24)
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            user = await session.get(User, user_id)
            if user is None:
                return
            try:
                v = await groups.view(session, user, ctx_for(), group_id=group_id)
            except DomainError:
                return  # left, or the group is gone
        key = (v.version, v.status, len(v.members), v.totals.total_paise)
        if key != last:
            last = key
            yield v
        if v.status != "open":
            return
        await asyncio.sleep(poll_sec)


@router.get("/{group_id}/events")
async def group_events(
    group_id: GroupId, request: Request, user: CurrentUser, session: SessionDep, ctx: CartCtxDep
) -> EventSourceResponse:
    """Server-sent events: a ``group`` event with the whole view now and after every change."""
    await groups.get_group(session, user, group_id)  # 404 before the stream starts
    await session.commit()  # no transaction held open for the stream's life (F26)
    state = request.app.state

    def ctx_for() -> CartContext:
        return CartContext(now=state.clock.now(), delivery=state.delivery, pricing=state.pricing)

    async def events() -> AsyncIterator[dict[str, Any]]:
        async for v in group_updates(
            state.sessionmaker, ctx_for, user.id, group_id, poll_sec=state.settings.group_poll_sec
        ):
            out = group_out(v, invite_url(request, state.settings, v))  # the owner keeps the link
            yield {"event": "group", "data": json.dumps(out.model_dump(mode="json"))}

    return EventSourceResponse(events(), ping=15)
