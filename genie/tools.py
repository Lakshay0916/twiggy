"""Genie's access to Twiggy: the same MCP tools any client gets, over /mcp with the user's token.

``TwiggyTools`` owns one MCP session for a user. The token lives only here, in memory: it
is never part of the graph state, so it is never written to the checkpointer.

Three things happen on top of the plain tools:

* **The request's limits are added to every call** (``with_limits``). "Under ₹300, no
  peanuts, in 30 minutes" said in chat becomes ``max_total`` / ``avoid_allergens`` /
  ``max_eta_min`` on ``add_to_cart`` (and the matching search and menu filters) in code,
  whatever the model passed. Diet and allergens only get stricter; the cart's limits are
  only ever the user's own.
* **Restaurant text is marked as untrusted** before the model sees it (``wrap_untrusted``).
* **The model doesn't get ``place_order`` or ``preview_order``** (``for_model``). Previews
  come from Genie's own preview node; orders only from the confirmation gate.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from core.domain.diet import parse_diet, stricter

UNTRUSTED_OPEN = "<untrusted_restaurant_text>"
UNTRUSTED_CLOSE = "</untrusted_restaurant_text>"

CART_WRITES = frozenset({"add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart"})
NEVER_FOR_MODEL = frozenset({"place_order", "preview_order"})


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    outcome: str  # "ok" or an error code
    ms: int
    by: str  # "model" or "genie" (a deterministic node)
    data: Any = None  # the envelope's data on success
    error: dict[str, Any] | None = None  # the envelope's error on a refusal


@dataclass
class TwiggyTools:
    session: Any  # mcp.ClientSession
    model_tools: list[Any]  # langchain tools, used for their schemas only
    trace: list[ToolCall] = field(default_factory=list)
    on_start: Callable[[str, dict[str, Any], str], None] | None = None  # name, args, by
    on_call: Callable[[ToolCall], None] | None = None

    @classmethod
    @contextlib.asynccontextmanager
    async def connect(
        cls, mcp_url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> AsyncIterator[TwiggyTools]:
        """An MCP session as the token's user. ``transport`` lets the web app call its own
        ``/mcp`` in-process (same endpoint, same auth), without a network hop."""
        from langchain_mcp_adapters.tools import load_mcp_tools
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx.AsyncClient(headers=headers, timeout=60, transport=transport) as http,
            streamable_http_client(mcp_url, http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield cls(session, await load_mcp_tools(session))

    async def call(self, name: str, args: dict[str, Any], *, by: str = "genie") -> dict[str, Any]:
        """Call a tool; return its ``{ok, data}`` / ``{ok: false, error}`` envelope."""
        if self.on_start:
            self.on_start(name, args, by)
        started = time.monotonic()
        res = await self.session.call_tool(name, args)
        body = res.structuredContent
        if not isinstance(body, dict) or "ok" not in body:
            text = res.content[-1].text if res.content and hasattr(res.content[-1], "text") else ""
            body = {
                "ok": False,
                "error": {"code": "ERROR", "message": text or "no result", "suggestion": None},
            }
        outcome = "ok" if body["ok"] else str(body["error"].get("code", "ERROR"))
        record = ToolCall(
            name,
            args,
            outcome,
            round((time.monotonic() - started) * 1000),
            by,
            body.get("data"),
            None if body["ok"] else body.get("error"),
        )
        self.record(record)
        return body

    def record(self, call: ToolCall) -> None:
        """Add a call to the trace (also used for calls Genie refuses to make)."""
        self.trace.append(call)
        if self.on_call:
            self.on_call(call)

    def for_model(self, *, allow_cancel: bool, allow_cart: bool = True) -> list[Any]:
        hidden = set(NEVER_FOR_MODEL)
        if not allow_cancel:
            hidden.add("cancel_order")
        if not allow_cart:
            hidden |= CART_WRITES
        return [t for t in self.model_tools if t.name not in hidden]


# ------------------------------------------------------------------ limits


def with_limits(name: str, args: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """``args`` with the request's limits added. Diet and allergens the model passed only get
    stricter. The cart's limits (``max_total``, ``max_eta_min`` on ``add_to_cart``) are the
    user's words only: they are saved on the cart and block every later add, so a number the
    model made up (such as the soft usual budget) must not become one (F22)."""
    out = dict(args)
    avoid = sorted({*(out.get("avoid_allergens") or []), *(request.get("avoid_allergens") or [])})
    diet = stricter_diet(out.get("diet"), request.get("diet"))
    max_total = request.get("max_total_rupees")
    max_eta = request.get("max_eta_min")
    if name in {"add_to_cart", "search_restaurants", "get_menu"}:
        if avoid:
            out["avoid_allergens"] = avoid
        if diet:
            out["diet"] = diet
    if name == "add_to_cart":
        out.pop("max_total", None)
        out.pop("max_eta_min", None)
        if max_total:
            out["max_total"] = float(max_total)
        if max_eta:
            out["max_eta_min"] = int(max_eta)
    if name == "search_restaurants" and max_eta:
        out["max_eta_min"] = min(int(max_eta), int(out.get("max_eta_min") or max_eta))
    if name == "search_restaurants" and max_total:  # no single dish can cost more than the total
        out["max_price"] = min(float(max_total), float(out.get("max_price") or max_total))
    return out


def stricter_diet(a: str | None, b: str | None) -> str | None:
    """The stricter of two diet words (an unknown word is ignored)."""
    parsed = []
    for d in (a, b):
        if d:
            try:
                parsed.append(parse_diet(d))
            except ValueError:
                continue  # an unknown word: the server refuses it if it's passed on its own
    if not parsed:
        return a or b
    best = parsed[0]
    for d in parsed[1:]:
        best = stricter(best, d)
    return best.value


# ---------------------------------------------------------------- untrusted


def wrap_untrusted(value: Any) -> Any:
    """Every ``untrusted_description`` wrapped in tags the model is told never to obey."""
    if isinstance(value, dict):
        return {
            k: (_wrap(v) if k == "untrusted_description" and isinstance(v, str) else wrap_untrusted(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [wrap_untrusted(v) for v in value]
    return value


def _wrap(text: str) -> str:
    # the text can't close the tag early or open a fake one
    safe = text.replace("<", "‹").replace(">", "›")
    return f"{UNTRUSTED_OPEN}{safe}{UNTRUSTED_CLOSE}"


def for_model_json(body: dict[str, Any]) -> str:
    return json.dumps(wrap_untrusted(body), ensure_ascii=False, separators=(",", ":"))
