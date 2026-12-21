"""Genie's LangGraph state machine.

    START → extract → merge_profile → policy ─┬─ ASK     → clarify → END (mode CLARIFYING)
                                              ├─ ACT     → tool_loop ─┬─ cart changed → preview → END
                                              │                       └─ otherwise    → respond → END
                                              └─ CONFIRM → confirm_gate ─┬─ yes (twice if needed) → place
                                                                         ├─ edit / question → tool_loop
                                                                         └─ no / unclear / 1st of 2 → END
    place ─┬─ placed → END (mode PLACED)
           └─ summary out of date → preview (a new confirmation id, and a new yes)

Safety properties, all in code:

* ``place_order`` is called only by the ``place`` node. That node is reachable only from
  ``confirm_gate``, which runs only in AWAITING_CONFIRMATION and only on an allow-listed
  "yes" (``genie.confirm``). ``place`` checks all three again before calling.
* The model's tools never include ``place_order`` or ``preview_order``; a call to either is
  refused in the loop. ``cancel_order`` is offered only when the user asks to cancel.
* ``high_value_ack`` / ``budget_ack`` are sent only when the preview required them and the
  user gave a second, separate yes after being told why.
* The user's limits from chat are added to the model's tool calls in code (``with_limits``).
* The bearer token is in the per-turn runtime context, never in the saved state.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, TypedDict

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime

from genie import policy, render
from genie.confirm import Reply, classify
from genie.llm import ModelUnavailable
from genie.prompts import tool_loop_prompt
from genie.slots import Extractor
from genie.tools import CART_WRITES, ToolCall, TwiggyTools, for_model_json, with_limits

MAX_TOOL_CALLS_PER_TURN = 8
HISTORY = 12  # visible messages the tool loop sees
OUT_OF_DATE = {"CONFIRMATION_EXPIRED", "CONFIRMATION_USED", "CONFIRMATION_INVALID", "CART_CHANGED"}


class Mode(StrEnum):
    BROWSING = "BROWSING"
    CLARIFYING = "CLARIFYING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    PLACED = "PLACED"


class GenieState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]  # what the user and Genie said
    mode: str
    slots: dict[str, Any]  # this message's slots
    request: dict[str, Any]  # the current request's slots, merged over its messages
    profile: dict[str, Any]
    cart: dict[str, Any] | None
    route: str
    clarify_count_this_request: int
    pending_confirmation_id: str | None
    pending_preview: dict[str, Any] | None
    acks_needed: list[str]
    yes_count: int  # allow-listed yeses to the pending preview
    last_order_id: str | None
    cart_changed: bool
    draft: str  # the tool loop's text, shown before a preview


@dataclass
class GenieContext:
    tools: TwiggyTools  # the user's MCP session; not saved with the state


Rt = Runtime[GenieContext]

VAGUE_QUESTION = (
    "Happy to help! What are you in the mood for? A dish or cuisine, plus any budget or time limit, "
    "lets me pick well."
)
REASK = "I need a clear **yes** to place this order. Or tell me what to change."
DECLINED = (
    "Okay, I won't place it. Your cart is still there: tell me what to change, or ask for something else."
)
BUSY = (
    "Sorry, I'm very busy right now and couldn't finish that. Please try again in a minute; "
    "nothing was ordered."
)
STILL_WAITING = "Your order summary is still waiting: reply **yes** to place it, or tell me what to change."


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


def _last(state: GenieState, kind: type[BaseMessage]) -> str | None:
    for m in reversed(state.get("messages") or []):
        if isinstance(m, kind):
            return _text(m.content)
    return None


def _mode(state: GenieState) -> Mode:
    return Mode(state.get("mode") or Mode.BROWSING)


def _say(text: str, **update: Any) -> dict[str, Any]:
    return {"messages": [AIMessage(text)], **update}


def build_graph(*, chat: Any, extractor: Extractor, checkpointer: Any = None) -> Any:
    """Compile Genie. ``chat`` is a tool-calling chat model; ``extractor`` reads slots."""

    async def extract(state: GenieState) -> dict[str, Any]:
        slots = await extractor(
            _last(state, HumanMessage) or "", mode=_mode(state).value, last_reply=_last(state, AIMessage)
        )
        return {"slots": slots.model_dump(), "cart_changed": False, "draft": ""}

    async def merge_profile(state: GenieState, runtime: Rt) -> dict[str, Any]:
        tools = runtime.context.tools
        prof = await tools.call("get_profile", {})
        cart = await tools.call("view_cart", {})
        slots = state["slots"]
        fresh = (
            slots.get("intent") == "order"
            and _mode(state) in {Mode.BROWSING, Mode.PLACED}
            and not slots.get("references")
        )
        return {
            "profile": prof["data"] if prof["ok"] else state.get("profile") or {},
            "cart": cart["data"] if cart["ok"] else None,
            "request": policy.merge_request(state.get("request"), slots, fresh=fresh),
            "clarify_count_this_request": 0 if fresh else state.get("clarify_count_this_request", 0),
        }

    async def decide(state: GenieState, runtime: Rt) -> dict[str, Any]:
        mode = _mode(state)
        if mode == Mode.AWAITING_CONFIRMATION:
            return {"route": "confirm"}
        asked = state.get("clarify_count_this_request", 0) > 0
        if mode == Mode.CLARIFYING or asked or state["slots"].get("intent") != "order":
            return {"route": "act"}
        request, profile = state["request"], state.get("profile") or {}
        if question := policy.find_conflict(profile, request):
            return {"route": "ask", "draft": question}
        cart_empty = not (state.get("cart") or {}).get("items")
        if policy.is_vague(request, cart_empty=cart_empty):
            return {"route": "ask", "draft": VAGUE_QUESTION}
        if question := await _nothing_matches(runtime.context.tools, request):
            return {"route": "ask", "draft": question}
        return {"route": "act"}

    async def clarify(state: GenieState) -> dict[str, Any]:
        return _say(
            state["draft"],
            mode=Mode.CLARIFYING.value,
            clarify_count_this_request=state.get("clarify_count_this_request", 0) + 1,
        )

    async def tool_loop(state: GenieState, runtime: Rt) -> dict[str, Any]:
        tools = runtime.context.tools
        request = state.get("request") or {}
        offered = tools.for_model(allow_cancel=state["slots"].get("intent") == "cancel")
        allowed = {t.name for t in offered}
        model = chat.bind_tools(offered)
        system = tool_loop_prompt(
            profile=state.get("profile") or {},
            request=request,
            cart=state.get("cart"),
            asked_before=state.get("clarify_count_this_request", 0) > 0,
            awaiting=_mode(state) == Mode.AWAITING_CONFIRMATION,
            last_order_id=state.get("last_order_id"),
        )
        history = [m for m in state.get("messages") or [] if isinstance(m, HumanMessage | AIMessage)]
        messages: list[BaseMessage] = [SystemMessage(system), *history[-HISTORY:]]
        start, calls, draft = len(tools.trace), 0, ""
        while True:
            try:
                ai: AIMessage = await model.ainvoke(messages)
            except ModelUnavailable:  # every model in the chain is out of quota or down
                draft = BUSY
                break
            messages.append(ai)
            if not ai.tool_calls:
                draft = _text(ai.content).strip()
                break
            if calls >= MAX_TOOL_CALLS_PER_TURN:
                draft = (
                    "I couldn't finish that in one go. Could you tell me a bit more about what you'd like?"
                )
                break
            for call in ai.tool_calls:
                calls += 1
                name, args = call["name"], dict(call["args"])
                if name not in allowed:
                    tools.trace.append(ToolCall(name, args, "REFUSED", 0, "model"))
                    content = (
                        f"{name} is not available to you. Orders are placed only after the user "
                        "confirms the summary Twiggy shows them."
                    )
                    messages.append(ToolMessage(content, tool_call_id=call["id"], status="error"))
                    continue
                body = await tools.call(name, with_limits(name, args, request), by="model")
                messages.append(ToolMessage(for_model_json(body), tool_call_id=call["id"]))
        changed = any(c.name in CART_WRITES and c.outcome == "ok" for c in tools.trace[start:])
        return {"draft": draft, "cart_changed": changed}

    async def respond(state: GenieState) -> dict[str, Any]:
        mode = _mode(state)
        text = state.get("draft") or "Okay."
        if mode == Mode.AWAITING_CONFIRMATION:
            text += f"\n\n{STILL_WAITING}"
        return _say(text, mode=(Mode.BROWSING if mode == Mode.CLARIFYING else mode).value)

    async def preview(state: GenieState, runtime: Rt) -> dict[str, Any]:
        body = await runtime.context.tools.call("preview_order", {})
        lead = f"{state['draft']}\n\n" if state.get("draft") else ""
        if not body["ok"]:
            note = (
                ""
                if body["error"].get("code") == "CART_EMPTY" and lead
                else render.error_message(body["error"])
            )
            return _say(
                (lead + note).strip() or "Your cart is empty.",
                mode=Mode.BROWSING.value,
                pending_confirmation_id=None,
                pending_preview=None,
            )
        p = body["data"]
        return _say(
            lead + render.preview_message(p, state.get("profile") or {}),
            mode=Mode.AWAITING_CONFIRMATION.value,
            pending_confirmation_id=p["confirmation_id"],
            pending_preview=p,
            acks_needed=render.acks_needed(p),
            yes_count=0,
        )

    async def confirm_gate(state: GenieState) -> dict[str, Any]:
        reply = classify(_last(state, HumanMessage) or "")
        slots = state["slots"]
        if reply == Reply.YES:
            if state.get("acks_needed") and state.get("yes_count", 0) == 0:
                p = state.get("pending_preview") or {}
                return {
                    "route": "end",
                    "yes_count": 1,
                    **_say(render.second_ask_message(p, state.get("profile") or {})),
                }
            return {"route": "place"}
        if reply == Reply.NO:
            return {
                "route": "end",
                **_say(
                    DECLINED, mode=Mode.BROWSING.value, pending_confirmation_id=None, pending_preview=None
                ),
            }
        wants_change = slots.get("is_confirmation") == "edit" or slots.get("intent") in {"edit", "order"}
        if slots.get("is_confirmation") in {"yes", "no"} and not wants_change:
            return {"route": "end", **_say(REASK)}  # sounds like an answer, but not a clear one
        return {"route": "act"}

    async def place(state: GenieState, runtime: Rt) -> dict[str, Any]:
        cid = state.get("pending_confirmation_id")
        said_yes = classify(_last(state, HumanMessage) or "") == Reply.YES
        acks = state.get("acks_needed") or []
        if (
            _mode(state) != Mode.AWAITING_CONFIRMATION
            or not cid
            or not said_yes
            or (acks and state.get("yes_count", 0) < 1)
        ):  # unreachable through the graph's edges; checked again before the one call that orders
            return {"route": "end", **_say(REASK)}
        body = await runtime.context.tools.call(
            "place_order",
            {
                "confirmation_id": cid,
                "high_value_ack": render.HIGH_VALUE in acks,
                "budget_ack": render.BUDGET in acks,
            },
        )
        cleared: dict[str, Any] = {
            "pending_confirmation_id": None,
            "pending_preview": None,
            "acks_needed": [],
            "yes_count": 0,
        }
        if body["ok"]:
            order = body["data"]
            return {
                "route": "end",
                "last_order_id": str(order["order_id"]),
                "request": {},
                "clarify_count_this_request": 0,
                **cleared,
                **_say(render.placed_message(order), mode=Mode.PLACED.value),
            }
        error = body["error"]
        if error.get("code") in OUT_OF_DATE:
            return {
                "route": "preview",
                "draft": f"That summary was out of date ({render.error_message(error)}). Here's a fresh one.",
                **cleared,
            }
        return {"route": "end", **cleared, **_say(render.error_message(error), mode=Mode.BROWSING.value)}

    g = StateGraph(GenieState, context_schema=GenieContext)
    g.add_node("extract", extract)
    g.add_node("merge_profile", merge_profile)
    g.add_node("policy", decide)
    g.add_node("clarify", clarify)
    g.add_node("tool_loop", tool_loop)
    g.add_node("respond", respond)
    g.add_node("preview", preview)
    g.add_node("confirm_gate", confirm_gate)
    g.add_node("place", place)

    g.add_edge(START, "extract")
    g.add_edge("extract", "merge_profile")
    g.add_edge("merge_profile", "policy")
    g.add_conditional_edges(
        "policy", lambda s: s["route"], {"ask": "clarify", "act": "tool_loop", "confirm": "confirm_gate"}
    )
    g.add_edge("clarify", END)
    g.add_conditional_edges(
        "tool_loop", lambda s: "preview" if s.get("cart_changed") else "respond", ["preview", "respond"]
    )
    g.add_edge("respond", END)
    g.add_edge("preview", END)
    g.add_conditional_edges(
        "confirm_gate", lambda s: s["route"], {"place": "place", "act": "tool_loop", "end": END}
    )
    g.add_conditional_edges("place", lambda s: s["route"], {"preview": "preview", "end": END})
    return g.compile(checkpointer=checkpointer)


async def _nothing_matches(tools: TwiggyTools, request: dict[str, Any]) -> str | None:
    """None if the request's hard limits find something; else the one clarifying question.
    A refused search (say, an unknown cuisine word) asks nothing: the tool loop explains it."""

    class Refused(Exception):
        pass

    async def found(drop: str | None) -> dict[str, Any] | None:
        for term in request.get("food_terms") or [None]:
            body = await tools.call("search_restaurants", policy.search_args(request, term=term, drop=drop))
            if not body["ok"]:
                raise Refused
            if body["data"]["count"] > 0:
                return dict(body["data"])
        return None

    try:
        if await found(None) is not None:
            return None
        for drop in policy.relaxations(request):
            if (hit := await found(drop)) is not None:
                return policy.relax_question(request, drop, hit)
    except Refused:
        return None
    return policy.relax_question(request, None, None)


async def run_turn(graph: Any, tools: TwiggyTools, thread_id: str, text: str) -> str:
    """One user message through the graph; Genie's reply."""
    out = await graph.ainvoke(
        {"messages": [HumanMessage(text)]},
        {"configurable": {"thread_id": thread_id}},
        context=GenieContext(tools=tools),
    )
    return _text(out["messages"][-1].content)
