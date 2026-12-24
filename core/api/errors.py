"""Map DomainError / validation errors to a uniform JSON error envelope."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from core.domain.errors import DomainError, ErrorCode

HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.CONFLICT: 409,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.INVITE_INVALID: 404,
    ErrorCode.INVITE_EXPIRED: 410,
}


def status_for(code: ErrorCode) -> int:
    # Business-rule refusals (allergen, budget, confirmation, ...) are 409 Conflict.
    return HTTP_STATUS.get(code, 409)


def error_response(err: DomainError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if err.code is ErrorCode.UNAUTHORIZED else None
    return JSONResponse(status_code=status_for(err.code), content={"error": err.as_dict()}, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain(_: Request, exc: DomainError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {"loc": [str(p) for p in e.get("loc", ())], "msg": str(e.get("msg", ""))} for e in exc.errors()
        ]
        first = details[0] if details else {"loc": [], "msg": "invalid request"}
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": ErrorCode.VALIDATION_ERROR.value,
                    "message": f"{'.'.join(first['loc'][1:]) or 'body'}: {first['msg']}",
                    "suggestion": "Check the request fields against the API schema",
                    "details": details,
                }
            },
        )
