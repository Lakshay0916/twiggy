"""Strict tool arguments: unknown or invalid arguments become a VALIDATION_ERROR envelope.

FastMCP validates arguments with a pydantic model that *ignores* unknown keys, and turns a
validation failure into a plain-text error. Both hurt an agent that doesn't know our tools:

* A misnamed limit disappears. ``add_to_cart(dish_id=..., allergens=["peanut"])`` or
  ``budget=300`` would succeed while the server never saw the limit, and the agent would
  believe it was enforced.
* A plain-text error has no ``error.code`` / ``suggestion`` to act on, unlike every other
  refusal.

``make_strict`` wraps each registered tool's argument validation. An unknown argument is
refused, naming the closest real one. A value the schema rejects comes back as the same
``{ok: false, error}`` envelope (with ``isError``) as a domain refusal.

This hooks ``FuncMetadata.call_fn_with_arg_validation`` (mcp 1.30); the MCP tests pin the
behaviour, so an SDK change that bypasses it fails loudly.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError

Validate = Callable[[Callable[..., Any], bool, dict[str, Any], dict[str, Any] | None], Awaitable[Any]]


def error_result(code: str, message: str, suggestion: str | None) -> CallToolResult:
    payload = {"ok": False, "error": {"code": code, "message": message, "suggestion": suggestion}}
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structuredContent=payload, isError=True
    )


def _describe(e: ValidationError) -> str:
    parts = []
    for err in e.errors():
        where = ".".join(str(p) for p in err["loc"]) or "arguments"
        parts.append(f"{where}: {err['msg']}")
    return "; ".join(parts)


def _strict(tool_name: str, allowed: list[str], validate: Validate) -> Validate:
    async def call(
        fn: Callable[..., Any],
        fn_is_async: bool,
        arguments: dict[str, Any],
        direct: dict[str, Any] | None,
    ) -> Any:
        unknown = sorted(set(arguments) - set(allowed))
        if unknown:
            hints = [
                f"'{u}' -> '{m[0]}'"
                for u in unknown
                if (m := difflib.get_close_matches(u, allowed, n=1, cutoff=0.5))
            ]
            return error_result(
                "VALIDATION_ERROR",
                f"{tool_name} has no argument(s) {', '.join(repr(u) for u in unknown)}; nothing was done",
                ("Did you mean " + ", ".join(hints) + "? " if hints else "")
                + f"Allowed: {', '.join(allowed) or 'none'}.",
            )
        try:
            return await validate(fn, fn_is_async, arguments, direct)
        except ValidationError as e:
            return error_result(
                "VALIDATION_ERROR",
                f"invalid arguments for {tool_name}: {_describe(e)}",
                "Fix the arguments and call the tool again.",
            )

    return call


def make_strict(mcp: FastMCP) -> None:
    """Apply strict argument handling to every tool registered on ``mcp``."""
    for tool in mcp._tool_manager.list_tools():
        meta = tool.fn_metadata
        allowed = [f.alias or name for name, f in meta.arg_model.model_fields.items()]
        # FuncMetadata is a pydantic model: set the instance attribute directly
        object.__setattr__(
            meta, "call_fn_with_arg_validation", _strict(tool.name, allowed, meta.call_fn_with_arg_validation)
        )
