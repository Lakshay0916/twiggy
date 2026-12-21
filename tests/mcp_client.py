"""A thin wrapper over the official MCP SDK client, used by the MCP tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult


@dataclass
class ToolCall:
    raw: CallToolResult

    @property
    def body(self) -> dict[str, Any]:
        assert self.raw.structuredContent is not None, self.raw
        return dict(self.raw.structuredContent)

    @property
    def ok(self) -> bool:
        return bool(self.body["ok"])

    @property
    def data(self) -> dict[str, Any]:
        assert self.ok, self.body
        return dict(self.body["data"])

    @property
    def code(self) -> str:
        assert not self.ok, self.body
        return str(self.body["error"]["code"])


class Mcp:
    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def call(self, tool: str, **args: Any) -> ToolCall:
        result = await self.session.call_tool(tool, args)
        call = ToolCall(result)
        if result.structuredContent is not None:
            # a refusal is both ok=false and isError=true
            assert result.isError == (not call.ok), result
        return call


@asynccontextmanager
async def mcp_session(url: str, token: str | None) -> AsyncIterator[Mcp]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        httpx.AsyncClient(headers=headers, timeout=30) as http,
        streamable_http_client(url, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield Mcp(session)


async def eval_token(base_url: str, **profile: Any) -> str:
    """An eval user's bearer token from the live server (veg, Bengaluru, no budget by default)."""
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": None, **profile}
    async with httpx.AsyncClient(base_url=base_url) as c:
        r = await c.post("/api/eval/token", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["token"])
