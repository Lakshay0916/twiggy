"""Bearer auth for the MCP endpoint.

Every HTTP request must carry ``Authorization: Bearer <token>`` (a ``twg_`` API token or a
session JWT). It is resolved to a user **before** the MCP server sees the request; a
missing, invalid, revoked or expired token gets a 401 and no tool ever runs.

The user id goes into the request's scope state. Tools read it from
``ctx.request_context.request`` (``current_user_id``). A contextvar would not work here:
in stateless mode the SDK runs the MCP server in the session manager's task group, not in
the request's task, so contextvars set by middleware don't reach the tool.
"""

from __future__ import annotations

import uuid
from typing import Any

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from core.api.deps import user_from_credential
from core.domain.errors import DomainError, ErrorCode

USER_KEY = "twiggy_user_id"


def _unauthorized(message: str) -> JSONResponse:
    err = DomainError(
        ErrorCode.UNAUTHORIZED,
        message,
        "Send 'Authorization: Bearer <token>'. Get a token from POST /api/eval/token or the web app.",
    )
    return JSONResponse(
        {"error": err.as_dict()},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="twiggy"'},
    )


class BearerAuth:
    def __init__(self, app: ASGIApp, state: Any) -> None:
        self.app = app
        self.state = state  # the FastAPI app.state (sessionmaker, settings, clock)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        scheme, _, token = Headers(scope=scope).get("authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            await _unauthorized("missing bearer token")(scope, receive, send)
            return
        async with self.state.sessionmaker() as session:
            user = await user_from_credential(session, token, self.state.settings, self.state.clock)
        if user is None:
            await _unauthorized("invalid, revoked or expired token")(scope, receive, send)
            return
        scope["state"] = {**scope.get("state", {}), USER_KEY: user.id}
        await self.app(scope, receive, send)


def current_user_id(request: Any) -> uuid.UUID | None:
    """The authenticated user id for an MCP request (set by ``BearerAuth``)."""
    if request is None:
        return None
    state = getattr(request, "scope", {}).get("state", {})
    value = state.get(USER_KEY)
    return value if isinstance(value, uuid.UUID) else None
