"""Typed domain errors shared by REST, MCP and Genie adapters."""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    UNAUTHORIZED = "UNAUTHORIZED"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    CONFLICT = "CONFLICT"
    ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
    DIET_CONFLICT = "DIET_CONFLICT"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    OUT_OF_DELIVERY_RANGE = "OUT_OF_DELIVERY_RANGE"
    ETA_EXCEEDED = "ETA_EXCEEDED"
    CART_RESTAURANT_MISMATCH = "CART_RESTAURANT_MISMATCH"
    CART_EMPTY = "CART_EMPTY"
    CART_CHANGED = "CART_CHANGED"
    CONFIRMATION_INVALID = "CONFIRMATION_INVALID"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    CONFIRMATION_USED = "CONFIRMATION_USED"
    HIGH_VALUE_ACK_REQUIRED = "HIGH_VALUE_ACK_REQUIRED"
    OVER_BUDGET = "OVER_BUDGET"
    BUDGET_ACK_REQUIRED = "BUDGET_ACK_REQUIRED"
    CANCEL_NOT_ALLOWED = "CANCEL_NOT_ALLOWED"
    RATE_LIMITED = "RATE_LIMITED"
    INVITE_INVALID = "INVITE_INVALID"
    INVITE_EXPIRED = "INVITE_EXPIRED"
    GROUP_CLOSED = "GROUP_CLOSED"


class DomainError(Exception):
    """A rule violation with a machine-readable code and a hint for the caller."""

    def __init__(self, code: ErrorCode, message: str, suggestion: str | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.suggestion = suggestion

    def as_dict(self) -> dict[str, str | None]:
        return {"code": self.code.value, "message": self.message, "suggestion": self.suggestion}
