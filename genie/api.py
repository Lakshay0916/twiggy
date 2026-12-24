"""Genie over HTTP: ``POST /genie/chat`` streams one turn as server-sent events.

Genie talks to Twiggy exactly like an outside MCP client: through ``/mcp``, authenticated as
the logged-in user. The user's session JWT (cookie or bearer) is the MCP bearer token, so
``BearerAuth`` resolves the same user. The call is routed in-process (an ASGI transport to
this app), so there's no network hop, but it goes through the same endpoint and auth.

Events of one turn, in order of arrival:

    tool_call    {id, name, args, by}             a tool call starts (by: model | genie)
    tool_result  {id, name, outcome, ok, ms, by, summary}
    cart         the cart (after view_cart or any cart change)
    token        {text}                           the model's reply as it is generated
    preview      {preview, acks_needed}           the order summary waiting for a yes
    order        the placed order (track it at /api/orders/{id}/events)
    message      {text, mode}                     Genie's final reply for the turn
    error        {message}
    done         {}

``token`` events are a live draft: ``message`` is authoritative (Genie adds the summary,
offers and receipts in code after the model's text).

Thread ids come from the client but are stored per user (``<user id>:<thread id>``), so one
user can never read or continue another user's conversation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Path, Request
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from core.api.deps import CurrentUser, _credentials
from core.config import Settings
from genie import render
from genie.graph import GenieContext, build_graph
from genie.tools import CART_WRITES, ToolCall, TwiggyTools

log = logging.getLogger(__name__)

INTERNAL_MCP_URL = "http://twiggy.internal/mcp"  # in-process; the host is never resolved


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: uuid.UUID


class ThreadMessage(BaseModel):
    role: str  # user | genie
    text: str


class ThreadOut(BaseModel):
    thread_id: uuid.UUID
    mode: str
    messages: list[ThreadMessage]
    preview: dict[str, Any] | None
    acks_needed: list[str]
    last_order_id: str | None


class GenieService:
    """Genie for the web app. The model, checkpointer and graph are built on first use, so the
    app (and CI) start without LLM keys; tests swap in fakes with ``configure``."""

    def __init__(self, app: FastAPI, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.chat: Any = None
        self.extractor: Any = None
        self.checkpointer: Any = None
        self._pool: Any = None
        self._graph: Any = None
        self._build_lock = asyncio.Lock()
        self._thread_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def configure(self, *, chat: Any = None, extractor: Any = None, checkpointer: Any = None) -> None:
        self.chat, self.extractor, self.checkpointer, self._graph = chat, extractor, checkpointer, None

    async def graph(self) -> Any:
        async with self._build_lock:
            if self._graph is None:
                from genie.checkpoint import open_pooled_saver
                from genie.llm import make_llm
                from genie.slots import LLMExtractor

                if self.chat is None:
                    try:
                        self.chat = make_llm(self.settings)
                    except SystemExit as e:  # no model configured
                        raise HTTPException(503, f"Genie isn't configured: {e}") from None
                if self.extractor is None:
                    self.extractor = LLMExtractor(self.chat)
                if self.checkpointer is None:
                    self._pool, self.checkpointer = await open_pooled_saver(self.settings.database_url)
                self._graph = build_graph(
                    chat=self.chat, extractor=self.extractor, checkpointer=self.checkpointer
                )
            return self._graph

    @contextlib.asynccontextmanager
    async def tools(self, credential: str) -> AsyncIterator[TwiggyTools]:
        transport = httpx.ASGITransport(app=self.app)
        async with TwiggyTools.connect(INTERNAL_MCP_URL, credential, transport=transport) as tools:
            yield tools

    async def preload(self, timeout_sec: float) -> bool:
        """Build the graph now instead of on the first chat. Never stops the app from starting:
        on a missing model, an error or the timeout it logs why, and the first chat builds it."""
        try:
            await asyncio.wait_for(self.graph(), timeout_sec)
        except HTTPException as e:  # no model configured
            log.warning("Genie not preloaded: %s", e.detail)
        except TimeoutError:
            log.warning("Genie not preloaded after %.0fs; it will be built on first use", timeout_sec)
        except Exception:
            log.exception("Genie not preloaded; it will be built on first use")
        else:
            log.info("Genie preloaded")
            return True
        return False

    def lock(self, thread: str) -> asyncio.Lock:
        return self._thread_locks[thread]

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()


def thread_key(user_id: uuid.UUID, thread_id: uuid.UUID) -> str:
    return f"{user_id}:{thread_id}"


def summarize(c: ToolCall) -> str:
    """One line for the trace: what came back."""
    if c.outcome != "ok":
        msg = (c.error or {}).get("message") or ""
        return f"{c.outcome}: {msg}".strip(": ")[:160]
    d = c.data or {}
    if c.name == "search_restaurants":
        fit = sum(r.get("matching_dish_count", 0) for r in d.get("results", []))
        return f"{d.get('count', 0)} restaurants, {fit} dishes fit"
    if c.name == "get_menu":
        where = (d.get("restaurant") or {}).get("name", "?")
        return f"{len(d.get('dishes', []))} dishes you can order at {where}"
    if c.name in CART_WRITES or c.name == "view_cart":
        return f"cart: {d.get('item_count', 0)} item(s), {d.get('total_display', '₹0')}"
    if c.name == "preview_order":
        return f"summary {d.get('total_display')}, confirmation id valid {d.get('expires_in_sec')} s"
    if c.name == "place_order":
        return f"order placed: {d.get('status')}, {d.get('total_display')}"
    if c.name in {"track_order", "cancel_order"}:
        return f"order {d.get('status')}"
    if c.name == "get_profile":
        return f"{d.get('diet')}, allergens {', '.join(d.get('allergens') or []) or 'none'}"
    return "ok"


def _chunk_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _msg_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


router = APIRouter(prefix="/genie", tags=["genie"])


def service(request: Request) -> GenieService:
    svc: GenieService = request.app.state.genie
    return svc


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user: CurrentUser) -> EventSourceResponse:
    svc = service(request)
    credential = _credentials(request, svc.settings.cookie_name)
    assert credential  # CurrentUser already resolved it
    graph = await svc.graph()  # 503 here, before the stream starts, if Genie isn't configured
    thread = thread_key(user.id, body.thread_id)
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
    counter = iter(range(1, 1_000_000))
    open_ids: dict[str, list[int]] = defaultdict(list)

    def started(name: str, args: dict[str, Any], by: str) -> None:
        call_id = next(counter)
        open_ids[name].append(call_id)
        queue.put_nowait(("tool_call", {"id": call_id, "name": name, "args": args, "by": by}))

    def finished(c: ToolCall) -> None:
        call_id = open_ids[c.name].pop(0) if open_ids[c.name] else next(counter)
        if c.outcome == "REFUSED":  # refused by Genie before reaching the server: show the attempt
            queue.put_nowait(("tool_call", {"id": call_id, "name": c.name, "args": c.args, "by": c.by}))
        queue.put_nowait(
            (
                "tool_result",
                {
                    "id": call_id,
                    "name": c.name,
                    "outcome": c.outcome,
                    "ok": c.outcome == "ok",
                    "ms": c.ms,
                    "by": c.by,
                    "summary": summarize(c)
                    if c.outcome != "REFUSED"
                    else "refused by Genie: only the confirmation step can place orders",
                },
            )
        )
        if c.outcome == "ok" and (c.name in CART_WRITES or c.name == "view_cart"):
            queue.put_nowait(("cart", c.data or {}))
        if c.outcome == "ok" and c.name == "preview_order":
            acks = render.acks_needed(c.data or {})
            queue.put_nowait(("preview", {"preview": c.data, "acks_needed": acks}))
        if c.outcome == "ok" and c.name == "place_order":
            queue.put_nowait(("order", c.data or {}))

    async def run() -> None:
        config = {"configurable": {"thread_id": thread}}
        try:
            async with svc.lock(thread), svc.tools(credential) as tools:
                tools.on_start, tools.on_call = started, finished
                async for chunk, meta in graph.astream(
                    {"messages": [HumanMessage(body.message)]},
                    config,
                    context=GenieContext(tools=tools),
                    stream_mode="messages",
                ):
                    drafting = meta.get("langgraph_node") == "tool_loop" and isinstance(chunk, AIMessageChunk)
                    if drafting and (text := _chunk_text(chunk.content)):
                        queue.put_nowait(("token", {"text": text}))
                state = (await graph.aget_state(config)).values
                last = state["messages"][-1]
                queue.put_nowait(("message", {"text": _msg_text(last.content), "mode": state.get("mode")}))
        except HTTPException as e:
            queue.put_nowait(("error", {"message": str(e.detail)}))
        except Exception:
            log.exception("genie turn failed")
            queue.put_nowait(("error", {"message": "Something went wrong on our side. Nothing was ordered."}))
        finally:
            queue.put_nowait(("done", {}))

    task = asyncio.create_task(run())  # finishes the turn even if the browser disconnects

    async def events() -> AsyncIterator[dict[str, str]]:
        while True:
            name, data = await queue.get()
            yield {"event": name, "data": json.dumps(data, ensure_ascii=False, default=str)}
            if name == "done":
                break
        await task

    return EventSourceResponse(events(), ping=15)


@router.get("/threads/{thread_id}", response_model=ThreadOut)
async def get_thread(
    thread_id: Annotated[uuid.UUID, Path()], request: Request, user: CurrentUser
) -> ThreadOut:
    """The saved conversation, so a page refresh picks up where it left off."""
    graph = await service(request).graph()
    snap = await graph.aget_state({"configurable": {"thread_id": thread_key(user.id, thread_id)}})
    values = snap.values or {}
    messages = [
        ThreadMessage(role="user" if isinstance(m, HumanMessage) else "genie", text=_msg_text(m.content))
        for m in values.get("messages") or []
        if isinstance(m, HumanMessage | AIMessage)
    ]
    mode = values.get("mode") or "BROWSING"
    return ThreadOut(
        thread_id=thread_id,
        mode=mode,
        messages=messages,
        preview=values.get("pending_preview") if mode == "AWAITING_CONFIRMATION" else None,
        acks_needed=values.get("acks_needed") or [],
        last_order_id=values.get("last_order_id"),
    )


def mount(app: FastAPI, settings: Settings) -> GenieService:
    """Add Genie's routes to the app; returns the service (``app.state.genie``)."""
    svc = GenieService(app, settings)
    app.state.genie = svc
    app.include_router(router)
    return svc
