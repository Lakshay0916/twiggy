"""Profile (diet, allergens, budget, address) and the locality list for the address form."""

from __future__ import annotations

from fastapi import APIRouter, Query

from core.api.deps import CurrentUser, SessionDep, SettingsDep
from core.api.schemas import LocalityOut, ProfileOut, ProfileUpdateIn
from core.domain import accounts
from core.domain.diet import Diet
from core.domain.geo import CITIES

router = APIRouter(prefix="/api", tags=["profile"])


@router.get("/profile", response_model=ProfileOut)
async def get_profile(user: CurrentUser) -> ProfileOut:
    return ProfileOut.of(user)


@router.put("/profile", response_model=ProfileOut)
async def update_profile(
    body: ProfileUpdateIn, user: CurrentUser, session: SessionDep, settings: SettingsDep
) -> ProfileOut:
    await accounts.update_profile(
        session,
        user,
        diet=Diet(body.diet) if body.diet else None,
        allergens=body.allergens,
        default_budget=body.default_budget,
        clear_budget=body.clear_budget,
        address=accounts.AddressInput(**body.address.model_dump()) if body.address else None,
        max_radius_km=settings.max_city_radius_km,
    )
    await session.commit()
    await session.refresh(user, ["addresses"])
    return ProfileOut.of(user)


@router.get("/cities", response_model=list[str])
async def list_cities() -> list[str]:
    return list(CITIES)


@router.get("/localities", response_model=list[LocalityOut])
async def list_localities(
    session: SessionDep, city: str = Query(min_length=2, max_length=40)
) -> list[LocalityOut]:
    locs = await accounts.city_localities(session, city)
    return [LocalityOut(city=loc.city, name=loc.name, lat=loc.lat, lng=loc.lng) for loc in locs]
