"""Request dependencies: DB session, clock, settings and the authenticated user.

The user always comes from credentials (API bearer token, JWT bearer, or the web
session cookie), never from a request parameter.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.config import Settings
from core.db.models import User
from core.domain import accounts
from core.domain.cart import CartContext
from core.domain.clock import Clock
from core.domain.errors import DomainError, ErrorCode
from core.domain.eta import DeliveryParams
from core.security import API_TOKEN_PREFIX, decode_jwt


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_clock(request: Request) -> Clock:
    clock: Clock = request.app.state.clock
    return clock


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        yield session


def get_delivery(request: Request) -> DeliveryParams:
    params: DeliveryParams = request.app.state.delivery
    return params


def get_cart_context(request: Request) -> CartContext:
    return CartContext(
        now=request.app.state.clock.now(),
        delivery=request.app.state.delivery,
        pricing=request.app.state.pricing,
    )


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
ClockDep = Annotated[Clock, Depends(get_clock)]
DeliveryDep = Annotated[DeliveryParams, Depends(get_delivery)]
CartCtxDep = Annotated[CartContext, Depends(get_cart_context)]


def _credentials(request: Request, cookie_name: str) -> str | None:
    auth = request.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return request.cookies.get(cookie_name) or None


async def user_from_credential(
    session: AsyncSession, raw: str, settings: Settings, clock: Clock
) -> User | None:
    now = clock.now()
    if raw.startswith(API_TOKEN_PREFIX):
        return await accounts.resolve_api_token(session, raw, now=now)
    user_id = decode_jwt(raw, secret=settings.jwt_secret, now=now)
    return await accounts.get_user(session, user_id) if user_id else None


async def current_user(request: Request, session: SessionDep, settings: SettingsDep, clock: ClockDep) -> User:
    raw = _credentials(request, settings.cookie_name)
    if not raw:
        raise DomainError(
            ErrorCode.UNAUTHORIZED, "missing credentials", "Send 'Authorization: Bearer <token>'"
        )
    user = await user_from_credential(session, raw, settings, clock)
    if user is None:
        raise DomainError(ErrorCode.UNAUTHORIZED, "invalid, revoked or expired token")
    # End the read transaction now (the user stays loaded: expire_on_commit=False). Otherwise a
    # route that waits or streams holds it open, "idle in transaction", for its whole life: SSE
    # streams pinned a pooled connection each, and Genie's first-use CREATE INDEX CONCURRENTLY
    # waited forever on its own request's transaction (F26). The route's next query starts anew.
    await session.commit()
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def jwt_ttl(settings: Settings) -> timedelta:
    return timedelta(minutes=settings.jwt_ttl_min)
