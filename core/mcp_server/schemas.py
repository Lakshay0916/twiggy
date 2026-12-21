"""MCP tool outputs. Every tool returns ``{ok, data?, error?}``; ``data`` reuses the REST
output models so the two adapters can't drift apart."""

from __future__ import annotations

from pydantic import BaseModel, Field

from core.api.schemas import (
    CartOut,
    MenuOut,
    OrderOut,
    PreviewOut,
    RestaurantSummary,
    RulesOut,
    SearchMatch,
)


class ToolError(BaseModel):
    code: str = Field(description="machine-readable, e.g. ALLERGEN_CONFLICT, CONFIRMATION_EXPIRED")
    message: str
    suggestion: str | None = Field(default=None, description="what to do next")


class Envelope[T: BaseModel](BaseModel):
    ok: bool
    data: T | None = None
    error: ToolError | None = None


class McpSearchHit(RestaurantSummary, SearchMatch):
    """A search result. Descriptions are left out of search; get_menu has them."""


class McpSearchData(BaseModel):
    city: str
    applied_rules: RulesOut
    count: int
    total: int
    results: list[McpSearchHit]
    notes: list[str]


class OrderList(BaseModel):
    orders: list[OrderOut]


class SearchResult(Envelope[McpSearchData]):
    pass


class MenuResult(Envelope[MenuOut]):
    pass


class CartResult(Envelope[CartOut]):
    pass


class PreviewResult(Envelope[PreviewOut]):
    pass


class OrderResult(Envelope[OrderOut]):
    pass


class OrderListResult(Envelope[OrderList]):
    pass
