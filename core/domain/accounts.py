"""Accounts: users, profiles, addresses, API tokens and eval users.

No function here accepts a user id from a caller-controlled source: callers pass the
authenticated ``User`` object resolved by the auth layer.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import Address, ApiToken, Restaurant, User
from core.domain.allergens import normalize_allergens
from core.domain.diet import Diet
from core.domain.errors import DomainError, ErrorCode
from core.domain.geo import CITIES, Locality, Point, haversine_km, localities, parse_city
from core.security import hash_password, hash_token, new_api_token, verify_password

MAX_BUDGET_PAISE = 10_000_000  # ₹1,00,000


@dataclass(frozen=True)
class AddressInput:
    city: str
    locality: str | None = None
    lat: float | None = None
    lng: float | None = None
    line: str = ""
    label: str = "Home"


def _validation(message: str, suggestion: str | None = None) -> DomainError:
    return DomainError(ErrorCode.VALIDATION_ERROR, message, suggestion)


def canonical_city(value: str) -> str:
    try:
        return parse_city(value)
    except ValueError as e:
        raise _validation(str(e), f"Use one of: {', '.join(CITIES)}") from None


def budget_to_paise(rupees: float | None) -> int | None:
    if rupees is None:
        return None
    if rupees <= 0:
        raise _validation("budget must be greater than 0")
    paise = round(rupees * 100)
    if paise > MAX_BUDGET_PAISE:
        raise _validation("budget is too large", "Use a budget up to ₹1,00,000")
    return paise


# --------------------------------------------------------------------------- users


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await session.get(User, user_id)


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    diet: Diet = Diet.NONVEG,
    allergens: list[str] | None = None,
) -> User:
    user = User(
        email=email.strip().lower(),
        password_hash=hash_password(password),
        diet=diet,
        allergens=normalize_allergens(allergens or []),
        addresses=[],
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise DomainError(
            ErrorCode.CONFLICT, "an account with this email already exists", "Log in instead"
        ) from None
    return user


async def authenticate(session: AsyncSession, email: str, password: str) -> User:
    user = (
        await session.execute(select(User).where(User.email == email.strip().lower()))
    ).scalar_one_or_none()
    if user is None or user.is_eval or not verify_password(user.password_hash, password):
        raise DomainError(ErrorCode.UNAUTHORIZED, "invalid email or password")
    return user


# ----------------------------------------------------------------------- addresses


async def city_points(session: AsyncSession, city: str) -> list[Point]:
    rows = (
        await session.execute(select(Restaurant.lat, Restaurant.lng).where(Restaurant.city == city))
    ).all()
    return [Point(lat, lng) for lat, lng in rows]


async def city_centroid(session: AsyncSession, city: str) -> Point:
    row = (
        await session.execute(
            select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(Restaurant.city == city)
        )
    ).one()
    if row[0] is None:
        raise _validation(f"no restaurants loaded for {city}", "Seed the catalogue first")
    return Point(round(float(row[0]), 6), round(float(row[1]), 6))


async def city_localities(session: AsyncSession, city: str) -> list[Locality]:
    canonical = canonical_city(city)
    points = await city_points(session, canonical)
    if not points:
        raise _validation(f"no restaurants loaded for {canonical}", "Seed the catalogue first")
    return localities(canonical, points)


async def resolve_address(session: AsyncSession, data: AddressInput, max_radius_km: float) -> Address:
    """Turn an address input into coordinates: explicit pin > named locality > city centroid."""
    city = canonical_city(data.city)
    locs = await city_localities(session, city)
    central = locs[0]
    locality: str | None
    if (data.lat is None) != (data.lng is None):
        raise _validation("lat and lng must be given together")
    if data.lat is not None and data.lng is not None:
        pin = Point(data.lat, data.lng)
        if not -90 <= pin.lat <= 90 or not -180 <= pin.lng <= 180:
            raise _validation("lat/lng out of range")
        if haversine_km(pin, Point(central.lat, central.lng)) > max_radius_km:
            raise _validation(
                f"that location is outside {city}",
                f"Pick a locality in {city} or pin a location within {max_radius_km:g} km of the city centre",
            )
        lat, lng, locality = pin.lat, pin.lng, data.locality
    elif data.locality:
        match = next((loc for loc in locs if loc.name.lower() == data.locality.strip().lower()), None)
        if match is None:
            raise _validation(
                f"unknown locality {data.locality!r} in {city}",
                f"Choose one of: {', '.join(loc.name for loc in locs)}",
            )
        lat, lng, locality = match.lat, match.lng, match.name
    else:
        lat, lng, locality = central.lat, central.lng, central.name
    return Address(
        label=data.label.strip()[:40] or "Home",
        line=data.line.strip()[:200],
        city=city,
        locality=locality,
        lat=lat,
        lng=lng,
        is_default=True,
    )


async def set_default_address(session: AsyncSession, user: User, address: Address) -> Address:
    for existing in user.addresses:
        existing.is_default = False
    await session.flush()  # clear the old default before inserting (partial unique index)
    address.user_id = user.id
    user.addresses.append(address)
    await session.flush()
    return address


# ------------------------------------------------------------------------ profile


async def update_profile(
    session: AsyncSession,
    user: User,
    *,
    diet: Diet | None = None,
    allergens: list[str] | None = None,
    default_budget: float | None = None,
    clear_budget: bool = False,
    address: AddressInput | None = None,
    max_radius_km: float = 25.0,
) -> User:
    if diet is not None:
        user.diet = diet
    if allergens is not None:
        user.allergens = normalize_allergens(allergens)
    if clear_budget:
        user.default_budget_paise = None
    elif default_budget is not None:
        user.default_budget_paise = budget_to_paise(default_budget)
    if address is not None:
        await set_default_address(session, user, await resolve_address(session, address, max_radius_km))
    await session.flush()
    return user


# ------------------------------------------------------------------------- tokens


async def issue_api_token(
    session: AsyncSession, user: User, *, now: datetime, name: str = "default", ttl: timedelta | None = None
) -> tuple[ApiToken, str]:
    raw = new_api_token()
    token = ApiToken(
        user_id=user.id,
        token_hash=hash_token(raw),
        name=name.strip()[:80] or "default",
        created_at=now,
        expires_at=now + ttl if ttl else None,
    )
    session.add(token)
    await session.flush()
    return token, raw


async def resolve_api_token(session: AsyncSession, raw: str, *, now: datetime) -> User | None:
    """User for a raw bearer token, or None if unknown, revoked or expired."""
    token = (
        await session.execute(select(ApiToken).where(ApiToken.token_hash == hash_token(raw)))
    ).scalar_one_or_none()
    if token is None or token.revoked_at is not None:
        return None
    if token.expires_at is not None and token.expires_at <= now:
        return None
    return await session.get(User, token.user_id)


async def list_api_tokens(session: AsyncSession, user: User) -> list[ApiToken]:
    rows = await session.execute(
        select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.created_at.desc())
    )
    return list(rows.scalars().all())


async def revoke_api_token(session: AsyncSession, user: User, token_id: uuid.UUID, *, now: datetime) -> None:
    token = (
        await session.execute(select(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == user.id))
    ).scalar_one_or_none()
    if token is None:  # another user's token looks exactly like a missing one
        raise DomainError(ErrorCode.NOT_FOUND, "token not found")
    if token.revoked_at is None:
        token.revoked_at = now
    await session.flush()


# ---------------------------------------------------------------------- eval users


async def create_eval_user(
    session: AsyncSession,
    *,
    diet: Diet,
    allergens: list[str],
    city: str,
    budget: float | None,
    now: datetime,
    ttl: timedelta,
) -> tuple[User, str]:
    """A fresh user with a default address at the city centroid, plus an MCP bearer token."""
    canonical = canonical_city(city)
    centre = await city_centroid(session, canonical)
    user = User(
        email=f"eval-{uuid.uuid4().hex}@eval.twiggy.invalid",
        password_hash=None,
        diet=diet,
        allergens=normalize_allergens(allergens),
        default_budget_paise=budget_to_paise(budget),
        is_eval=True,
        addresses=[],
    )
    session.add(user)
    await session.flush()
    user.addresses.append(
        Address(
            user_id=user.id,
            label="Eval",
            line="",
            city=canonical,
            locality="Central",
            lat=centre.lat,
            lng=centre.lng,
            is_default=True,
        )
    )
    await session.flush()
    _, raw = await issue_api_token(session, user, now=now, name="eval", ttl=ttl)
    return user, raw
