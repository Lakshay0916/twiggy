"""Restaurant search and menus. Thin adapter over ``core.domain.catalog``."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Path, Query

from core.api.deps import ClockDep, CurrentUser, DeliveryDep, SessionDep
from core.api.schemas import (
    DishOut,
    MenuOut,
    MenuQuery,
    RestaurantOut,
    RulesOut,
    SearchHitOut,
    SearchOut,
    SearchQuery,
    inr,
    rupees,
)
from core.domain import catalog
from core.domain.diet import Diet
from core.domain.guardrails import Rules

router = APIRouter(prefix="/api", tags=["restaurants"])


def rules_out(rules: Rules) -> RulesOut:
    return RulesOut(diet=rules.diet, avoid_allergens=sorted(rules.avoid))


def dish_out(d: catalog.DishView) -> DishOut:
    data = asdict(d)
    paise = data.pop("price_paise")
    return DishOut(**data, price=rupees(paise), price_display=inr(paise))


def restaurant_out(r: catalog.RestaurantInfo) -> RestaurantOut:
    return RestaurantOut(**asdict(r))


def hit_out(h: catalog.RestaurantHit) -> SearchHitOut:
    return SearchHitOut(
        **asdict(h.restaurant),
        matching_dish_count=h.matching_dish_count,
        fastest_eta_min=h.fastest_eta_min,
        top_dishes=[dish_out(d) for d in h.top_dishes],
        no_match_reason=h.no_match_reason,
        excluded=h.excluded,
    )


@router.get("/restaurants", response_model=SearchOut)
async def search_restaurants(
    query: Annotated[SearchQuery, Query()],
    user: CurrentUser,
    session: SessionDep,
    clock: ClockDep,
    delivery: DeliveryDep,
) -> SearchOut:
    filters = catalog.SearchFilters(
        query=query.q,
        cuisine=query.cuisine,
        diet=Diet(query.diet) if query.diet else None,
        veg_only=query.veg_only,
        max_price_paise=round(query.max_price * 100) if query.max_price is not None else None,
        min_rating=query.min_rating,
        max_eta_min=query.max_eta_min,
        spice_min=query.spice_min,
        spice_max=query.spice_max,
        avoid_allergens=tuple(query.avoid_allergens),
        open_now=query.open_now,
        only_matching=query.only_matching,
        limit=query.limit,
    )
    result = await catalog.search_restaurants(session, user, filters, now=clock.now(), params=delivery)
    return SearchOut(
        city=result.city,
        applied_rules=rules_out(result.rules),
        count=len(result.results),
        total=result.total,
        results=[hit_out(h) for h in result.results],
        notes=result.notes,
    )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuOut)
async def get_menu(
    restaurant_id: Annotated[str, Path(min_length=1, max_length=16)],
    query: Annotated[MenuQuery, Query()],
    user: CurrentUser,
    session: SessionDep,
    clock: ClockDep,
    delivery: DeliveryDep,
) -> MenuOut:
    menu = await catalog.get_menu(
        session,
        user,
        restaurant_id,
        now=clock.now(),
        params=delivery,
        include_unavailable=query.include_unavailable,
        request_diet=Diet(query.diet) if query.diet else None,
        extra_avoid=query.avoid_allergens,
    )
    return MenuOut(
        restaurant=restaurant_out(menu.restaurant),
        applied_rules=rules_out(menu.rules),
        dishes=[dish_out(d) for d in menu.dishes],
        hidden_count=menu.hidden_count,
        notes=menu.notes,
    )
