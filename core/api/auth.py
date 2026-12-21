"""Signup / login / logout and personal MCP API tokens."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Response

from core.api.deps import ClockDep, CurrentUser, SessionDep, SettingsDep, jwt_ttl
from core.api.schemas import AuthOut, LoginIn, ProfileOut, SignupIn, TokenCreatedOut, TokenCreateIn, TokenOut
from core.config import Settings
from core.db.models import ApiToken, User
from core.domain import accounts
from core.domain.clock import Clock
from core.domain.diet import Diet
from core.security import create_jwt

router = APIRouter(prefix="/api", tags=["auth"])


def _session_response(response: Response, user: User, settings: Settings, clock: Clock) -> AuthOut:
    ttl = jwt_ttl(settings)
    token = create_jwt(user.id, secret=settings.jwt_secret, now=clock.now(), ttl=ttl)
    response.set_cookie(
        settings.cookie_name,
        token,
        max_age=int(ttl.total_seconds()),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    return AuthOut(access_token=token, profile=ProfileOut.of(user))


@router.post("/auth/signup", response_model=AuthOut, status_code=201)
async def signup(
    body: SignupIn, response: Response, session: SessionDep, settings: SettingsDep, clock: ClockDep
) -> AuthOut:
    user = await accounts.create_user(
        session,
        email=body.email,
        password=body.password,
        diet=Diet(body.diet) if body.diet else Diet.NONVEG,
        allergens=body.allergens,
    )
    await session.commit()
    return _session_response(response, user, settings, clock)


@router.post("/auth/login", response_model=AuthOut)
async def login(
    body: LoginIn, response: Response, session: SessionDep, settings: SettingsDep, clock: ClockDep
) -> AuthOut:
    user = await accounts.authenticate(session, body.email, body.password)
    return _session_response(response, user, settings, clock)


@router.post("/auth/logout", status_code=204)
async def logout(response: Response, settings: SettingsDep) -> Response:
    response.delete_cookie(settings.cookie_name)
    response.status_code = 204
    return response


def _token_out(t: ApiToken) -> TokenOut:
    return TokenOut(
        id=t.id, name=t.name, created_at=t.created_at, expires_at=t.expires_at, revoked_at=t.revoked_at
    )


@router.post("/tokens", response_model=TokenCreatedOut, status_code=201)
async def create_token(
    body: TokenCreateIn, user: CurrentUser, session: SessionDep, clock: ClockDep
) -> TokenCreatedOut:
    token, raw = await accounts.issue_api_token(session, user, now=clock.now(), name=body.name)
    await session.commit()
    return TokenCreatedOut(**_token_out(token).model_dump(), token=raw)


@router.get("/tokens", response_model=list[TokenOut])
async def list_tokens(user: CurrentUser, session: SessionDep) -> list[TokenOut]:
    return [_token_out(t) for t in await accounts.list_api_tokens(session, user)]


@router.delete("/tokens/{token_id}", status_code=204)
async def revoke_token(
    token_id: uuid.UUID, user: CurrentUser, session: SessionDep, clock: ClockDep
) -> Response:
    await accounts.revoke_api_token(session, user, token_id, now=clock.now())
    await session.commit()
    return Response(status_code=204)
