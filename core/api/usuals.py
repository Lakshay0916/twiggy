"""The user's usuals. Thin adapter over ``core.domain.usuals``; the MCP tool uses ``usuals_out``."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.deps import CartCtxDep, CurrentUser, SessionDep
from core.api.schemas import SkippedUsualOut, UsualItemOut, UsualOut, UsualsOut, inr, rupees
from core.db.models import User
from core.domain import usuals
from core.domain.cart import CartContext

router = APIRouter(prefix="/api", tags=["usuals"])

NOTE = (
    "A usual is a set of dishes delivered to this user at least twice. Only usuals that can be "
    "ordered right now are listed: open, deliverable and safe for the user's current diet and "
    "allergens. To order one, add its items with add_to_cart, then preview_order and ask the user."
)


def usuals_out(u: usuals.Usuals) -> UsualsOut:
    return UsualsOut(
        usuals=[
            UsualOut(
                restaurant_id=x.restaurant_id,
                restaurant_name=x.restaurant_name,
                items=[
                    UsualItemOut(
                        dish_id=i.dish_id, name=i.name, qty=i.qty, unit_price=rupees(i.unit_price_paise)
                    )
                    for i in x.items
                ],
                times_ordered=x.times_ordered,
                last_ordered_at=x.last_ordered_at,
                total=rupees(x.totals.total_paise),
                total_display=inr(x.totals.total_paise),
                eta_min=x.eta_min,
            )
            for x in u.usuals
        ],
        skipped=[
            SkippedUsualOut(
                restaurant_id=s.restaurant_id,
                restaurant_name=s.restaurant_name,
                dish_names=s.dish_names,
                times_ordered=s.times_ordered,
                code=s.code.value,
                reason=s.reason,
            )
            for s in u.skipped
        ],
        note=NOTE,
    )


async def get_usuals(session: AsyncSession, user: User, ctx: CartContext) -> UsualsOut:
    found = await usuals.find_usuals(session, user, now=ctx.now, delivery=ctx.delivery, pricing=ctx.pricing)
    return usuals_out(found)


@router.get("/usuals", response_model=UsualsOut)
async def list_usuals(user: CurrentUser, session: SessionDep, ctx: CartCtxDep) -> UsualsOut:
    return await get_usuals(session, user, ctx)
