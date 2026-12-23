"""Suggestions for right now. Thin adapter over ``core.domain.suggestions``; the MCP tool uses
``get_suggestions`` too."""

from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.deps import CartCtxDep, CurrentUser, SessionDep
from core.api.restaurants import dish_out
from core.api.schemas import SuggestionOut, SuggestionsOut, WeatherOut
from core.db.models import User
from core.domain import suggestions
from core.domain.cart import CartContext

router = APIRouter(prefix="/api", tags=["suggestions"])

NOTE = (
    "Suggestions re-rank dishes this user can order right now (their diet, allergens, open "
    "restaurants that deliver to them) by time of day and the city's weather. They never add a "
    "dish a search wouldn't return. Offer them; order one only if the user picks it: add_to_cart, "
    "preview_order, then the user's yes."
)
MEAL_LABEL = {
    suggestions.Meal.BREAKFAST: "Breakfast",
    suggestions.Meal.LUNCH: "Lunch",
    suggestions.Meal.SNACKS: "Snack",
    suggestions.Meal.DINNER: "Dinner",
}


def headline(s: suggestions.Suggestions) -> str | None:
    """'Raining in Bengaluru, fancy some hot Medu Vada?': the top suggestion, in one line."""
    if not s.items:
        return None
    top = s.items[0]
    dish, place = top.dish.name, top.restaurant_name
    w = s.weather
    if w and w.condition is suggestions.Condition.RAIN:
        return f"Raining in {s.city}, fancy some hot {dish} from {place}?"
    if w and w.condition is suggestions.Condition.COLD:
        return f"A cool {w.temperature_c:g}°C in {s.city}: how about a warm {dish} from {place}?"
    if w and w.condition is suggestions.Condition.HOT:
        return f"{w.temperature_c:g}°C in {s.city}: something light, like {dish} from {place}?"
    if s.meal is suggestions.Meal.LATE_NIGHT:
        return f"Late-night craving? {dish} from {place} is open now."
    return f"{MEAL_LABEL[s.meal]} time in {s.city}: how about {dish} from {place}?"


def suggestions_out(s: suggestions.Suggestions) -> SuggestionsOut:
    w = s.weather
    return SuggestionsOut(
        city=s.city,
        meal=s.meal.value,
        weather=(
            WeatherOut(
                city=w.city,
                condition=w.condition.value,
                temperature_c=w.temperature_c,
                precipitation_mm=w.precipitation_mm,
                observed_at=w.observed_at,
            )
            if w
            else None
        ),
        headline=headline(s),
        suggestions=[
            SuggestionOut(
                restaurant_id=i.restaurant_id,
                restaurant_name=i.restaurant_name,
                dish=dish_out(i.dish),
                reasons=i.reasons,
            )
            for i in s.items
        ],
        notes=s.notes,
        note=NOTE,
    )


async def get_suggestions(
    session: AsyncSession, user: User, ctx: CartContext, weather: suggestions.WeatherSource
) -> SuggestionsOut:
    found = await suggestions.suggest(session, user, now=ctx.now, params=ctx.delivery, weather=weather)
    return suggestions_out(found)


@router.get("/suggestions", response_model=SuggestionsOut)
async def list_suggestions(
    request: Request, user: CurrentUser, session: SessionDep, ctx: CartCtxDep
) -> SuggestionsOut:
    return await get_suggestions(session, user, ctx, request.app.state.weather)
