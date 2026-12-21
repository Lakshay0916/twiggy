"""Required contract: POST /api/eval/token -> {"token": "..."} usable as the MCP bearer."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request

from core.api.deps import ClockDep, SessionDep, SettingsDep
from core.api.ratelimit import SlidingWindowLimiter, client_ip
from core.api.schemas import EvalTokenIn, EvalTokenOut
from core.domain import accounts
from core.domain.diet import Diet
from core.domain.errors import DomainError, ErrorCode

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/token", response_model=EvalTokenOut, status_code=201)
async def eval_token(
    body: EvalTokenIn, request: Request, session: SessionDep, settings: SettingsDep, clock: ClockDep
) -> EvalTokenOut:
    if not settings.eval_token_enabled:
        raise DomainError(ErrorCode.NOT_FOUND, "eval tokens are disabled on this server")
    limiter: SlidingWindowLimiter = request.app.state.eval_limiter
    limiter.hit(client_ip(request, settings.trust_proxy))
    _, raw = await accounts.create_eval_user(
        session,
        diet=Diet(body.diet),
        allergens=body.allergens,
        city=body.city,
        budget=body.budget,
        now=clock.now(),
        ttl=timedelta(days=settings.eval_token_ttl_days),
    )
    await session.commit()
    return EvalTokenOut(token=raw)
