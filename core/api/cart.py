"""Cart routes. Thin adapter over ``core.domain.cart``: there is no cart id; the cart is
always the authenticated user's."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path

from core.api.deps import CartCtxDep, CurrentUser, SessionDep
from core.api.restaurants import rules_out
from core.api.schemas import (
    AddToCartIn,
    CartItemOut,
    CartOut,
    CartRestaurantOut,
    ConstraintsOut,
    UpdateCartItemIn,
    inr,
    rupees,
)
from core.domain import cart
from core.domain.diet import Diet
from core.domain.guardrails import SessionConstraints

router = APIRouter(prefix="/api/cart", tags=["cart"])

DishId = Annotated[str, Path(min_length=1, max_length=16)]


def cart_out(v: cart.CartView) -> CartOut:
    c = v.constraints
    return CartOut(
        restaurant=CartRestaurantOut(**vars(v.restaurant)) if v.restaurant else None,
        items=[
            CartItemOut(
                dish_id=line.dish_id,
                name=line.name,
                qty=line.qty,
                unit_price=rupees(line.unit_price_paise),
                line_total=rupees(line.line_total_paise),
                line_total_display=inr(line.line_total_paise),
                veg_type=line.veg_type,
                allergens=line.allergens,
                spice_level=line.spice_level,
                prep_time_min=line.prep_time_min,
                problem=line.problem,
                added_by=line.added_by,
            )
            for line in v.lines
        ],
        item_count=v.item_count,
        subtotal=rupees(v.totals.subtotal_paise),
        delivery_fee=rupees(v.totals.delivery_fee_paise),
        gst_included=rupees(v.totals.gst_included_paise),
        total=rupees(v.totals.total_paise),
        total_display=inr(v.totals.total_paise),
        eta_min=v.eta_min,
        constraints=ConstraintsOut(
            diet=c.diet,
            avoid_allergens=sorted(c.avoid),
            max_total=rupees(c.max_total_paise) if c.max_total_paise is not None else None,
            max_eta_min=c.max_eta_min,
        ),
        applied_rules=rules_out(v.rules),
        budget_status=v.budget_status.value,
        profile_budget=rupees(v.profile_budget_paise) if v.profile_budget_paise is not None else None,
        requires_high_value_ack=v.requires_high_value_ack,
        requires_budget_ack=v.requires_budget_ack,
        can_checkout=v.can_checkout,
        warnings=v.warnings,
    )


@router.get("", response_model=CartOut)
async def view_cart(user: CurrentUser, session: SessionDep, ctx: CartCtxDep) -> CartOut:
    return cart_out(await cart.view(session, user, ctx))


@router.post("/items", response_model=CartOut)
async def add_to_cart(body: AddToCartIn, user: CurrentUser, session: SessionDep, ctx: CartCtxDep) -> CartOut:
    constraints = SessionConstraints.build(
        diet=Diet(body.diet) if body.diet else None,
        avoid=body.avoid_allergens,
        max_total_paise=round(body.max_total * 100) if body.max_total is not None else None,
        max_eta_min=body.max_eta_min,
    )
    v = await cart.add_item(
        session,
        user,
        ctx,
        dish_id=body.dish_id,
        qty=body.qty,
        constraints=constraints,
        replace_cart=body.replace_cart,
    )
    await session.commit()
    return cart_out(v)


@router.patch("/items/{dish_id}", response_model=CartOut)
async def update_cart_item(
    dish_id: DishId, body: UpdateCartItemIn, user: CurrentUser, session: SessionDep, ctx: CartCtxDep
) -> CartOut:
    v = await cart.update_item_qty(session, user, ctx, dish_id=dish_id, qty=body.qty)
    await session.commit()
    return cart_out(v)


@router.delete("/items/{dish_id}", response_model=CartOut)
async def remove_from_cart(
    dish_id: DishId, user: CurrentUser, session: SessionDep, ctx: CartCtxDep
) -> CartOut:
    v = await cart.remove_item(session, user, ctx, dish_id=dish_id)
    await session.commit()
    return cart_out(v)


@router.delete("", response_model=CartOut)
async def clear_cart(user: CurrentUser, session: SessionDep, ctx: CartCtxDep) -> CartOut:
    v = await cart.clear(session, user, ctx)
    await session.commit()
    return cart_out(v)
