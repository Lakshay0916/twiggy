"""Genie's LangGraph state machine.

    START → extract → merge_profile → policy ─┬─ ASK     → clarify → END (mode CLARIFYING)
                                              ├─ USUAL   → usual ─┬─ one → fill_usual → preview
                                              │                   └─ several / none → END (one question)
                                              ├─ PICKED  → fill_usual → preview (a usual Genie offered)
                                              ├─ ACT     → tool_loop ─┬─ cart changed → preview → END
                                              │                       └─ otherwise    → respond → END
                                              └─ CONFIRM → confirm_gate ─┬─ yes (twice if needed) → place
                                                                         ├─ edit / question → tool_loop
                                                                         └─ no / unclear / 1st of 2 → END
                                              └─ LIMIT   → limit_gate ─┬─ yes / "raise it" → raise_limit
                                                                         ├─ "keep it" / no   → preview
                                                                         └─ anything else    → tool_loop
    tool_loop ── edit refused for the ₹ limit → over_limit ─┬─ user already raised it → raise_limit
                                                             └─ otherwise → offer → END (LIMIT_OFFER)
    raise_limit → preview (a new summary at the new total, needing a new yes)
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
* A ₹ limit goes up only on the user's own words: a number in their message ("up to ₹600 is
  fine"), or a yes to Genie's offer of the exact total, computed from the server's refusal.
  Raising rebuilds the cart under the new limit and always ends in a new preview and a new yes.
* The bearer token is in the per-turn runtime context, never in the saved state.
"""

from __future__ import annotations

import re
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
from genie.i18n import MESSAGES, t
from genie.llm import ModelUnavailable
from genie.prompts import tool_loop_prompt
from genie.slots import ExtractionFailed, Extractor
from genie.tools import (
    CART_WRITES,
    NEVER_FOR_MODEL,
    ToolCall,
    TwiggyTools,
    for_model_json,
    stricter_diet,
    with_limits,
)

MAX_TOOL_CALLS_PER_TURN = 8
HISTORY = 12  # visible messages the tool loop sees
CLAIM_NUDGE = (
    "(A note from Twiggy, not the user: your reply says you changed the cart, but no cart change "
    "succeeded this turn and the cart is as it was. Call add_to_cart now for a dish the user asked "
    "for, or tell the user plainly that nothing was added.)"
)
OUT_OF_DATE = {"CONFIRMATION_EXPIRED", "CONFIRMATION_USED", "CONFIRMATION_INVALID", "CART_CHANGED"}


class Mode(StrEnum):
    BROWSING = "BROWSING"
    CLARIFYING = "CLARIFYING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    PLACED = "PLACED"
    LIMIT_OFFER = "LIMIT_OFFER"  # an edit broke the ₹ limit; Genie offered to raise it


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
    over_limit: dict[str, Any] | None  # this turn's edit refused for the ₹ limit: call, total
    limit_offer: dict[str, Any] | None  # what LIMIT_OFFER offers: amount, limit, the edit to redo
    raise_to: float | None
    relax_offer: str | None  # the limit Genie's "nothing matches" question offered to drop
    language: str  # the conversation's language for code-written messages: en or hinglish
    usual_options: list[dict[str, Any]] | None  # the usuals Genie's question offered
    usual_choice: dict[str, Any] | None  # the usual to put in the cart this turn


@dataclass
class GenieContext:
    tools: TwiggyTools  # the user's MCP session; not saved with the state


Rt = Runtime[GenieContext]

VAGUE_QUESTION = MESSAGES["vague_question"]["en"]
REASK = MESSAGES["reask"]["en"]
DECLINED = MESSAGES["declined"]["en"]
BUSY = MESSAGES["busy"]["en"]
KEPT = MESSAGES["kept"]["en"]
KEEP_WORDS = ("keep", "rehne do", "as it is", "leave it")
_TOTAL = re.compile(r"total would be ₹([0-9,]+(?:\.[0-9]+)?)")
STILL_WAITING = MESSAGES["still_waiting"]["en"]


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


def _lang(state: GenieState) -> str:
    return state.get("language") or "en"


def build_graph(*, chat: Any, extractor: Extractor, checkpointer: Any = None) -> Any:
    """Compile Genie. ``chat`` is a tool-calling chat model; ``extractor`` reads slots."""

    async def extract(state: GenieState) -> dict[str, Any]:
        try:
            slots = await extractor(
                _last(state, HumanMessage) or "", mode=_mode(state).value, last_reply=_last(state, AIMessage)
            )
        except ExtractionFailed:  # nothing is done on a message Genie couldn't read (F13)
            return {"route": "busy", **_say(t(_lang(state), "busy"))}
        return {
            "slots": slots.model_dump(),
            "cart_changed": False,
            "draft": "",
            "over_limit": None,
            "route": "read",
        }

    async def merge_profile(state: GenieState, runtime: Rt) -> dict[str, Any]:
        tools = runtime.context.tools
        prof = await tools.call("get_profile", {})
        cart = await tools.call("view_cart", {})
        slots = state["slots"]
        text = _last(state, HumanMessage) or ""
        usual = policy.wants_usual(text, slots)
        # The model's last reply asked something ("Which would you like?") and this message adds
        # nothing of its own ("you choose, anything that fits"): it answers that question, so the
        # request so far stands (F21). Genie's own questions are already handled as CLARIFYING.
        answering = (
            _mode(state) == Mode.BROWSING
            and bool(state.get("request"))
            and (_last(state, AIMessage) or "").rstrip().endswith("?")
            and policy.is_vague(slots, cart_empty=True)
            and not usual
        )
        # "Show me the order summary" after "jain food, gluten free", with nothing in the cart:
        # the user wants Genie to choose by what they said. Read as a question, the turn couldn't
        # touch the cart and Genie kept saying "your cart is empty" (F29). It's an order that
        # answers the model's offer, so the request stands and Genie acts.
        empty = bool(cart["ok"]) and not (cart.get("data") or {}).get("items")
        proceeding = (
            _mode(state) == Mode.BROWSING
            and slots.get("intent") in {"question", "chitchat", "order"}
            and policy.is_vague(slots, cart_empty=True)
            and policy.asks_to_proceed(text, state.get("request"), cart_empty=empty)
            and not usual
        )
        if proceeding:
            slots = {**slots, "intent": "order"}
            answering = True
        fresh = (
            slots.get("intent") == "order"
            and _mode(state) in {Mode.BROWSING, Mode.PLACED}
            and (not slots.get("references") or usual)
            and not answering
        )
        request = policy.merge_request(state.get("request"), slots, fresh=fresh)
        lang = policy.reply_language(state.get("language"), slots, text)
        request["language"] = lang
        drop = state.get("relax_offer")
        if drop and _mode(state) == Mode.CLARIFYING and not fresh:
            declined = classify(text) == Reply.NO
            if not declined and slots.get("is_confirmation") != "no":  # the offer was taken
                request = policy.relax(request, drop, slots)
        return {
            "slots": slots,
            "profile": prof["data"] if prof["ok"] else state.get("profile") or {},
            "cart": cart["data"] if cart["ok"] else None,
            "request": request,
            # an answer to the model's question counts as the one question asked: act, don't ask again
            "clarify_count_this_request": 0
            if fresh
            else max(state.get("clarify_count_this_request", 0), 1 if answering else 0),
            "relax_offer": None,
            "language": lang,
            "usual_options": None,  # an offer stands for one reply
            "usual_choice": policy.pick_usual(text, state.get("usual_options") or [])
            if _mode(state) == Mode.CLARIFYING
            else None,
        }

    async def decide(state: GenieState, runtime: Rt) -> dict[str, Any]:
        mode = _mode(state)
        if mode == Mode.AWAITING_CONFIRMATION:
            return {"route": "confirm"}
        if mode == Mode.LIMIT_OFFER:
            return {"route": "limit"}
        if state.get("usual_choice"):  # the reply picked one of the usuals Genie offered
            return {"route": "fill"}
        intent = state["slots"].get("intent")
        if intent in {"order", "edit", "question", "chitchat"} and policy.wants_usual(
            _last(state, HumanMessage) or "", state["slots"]
        ):
            return {"route": "usual"}
        asked = state.get("clarify_count_this_request", 0) > 0
        if mode == Mode.CLARIFYING or asked:
            return {"route": "act"}
        request, profile = state["request"], state.get("profile") or {}
        cart_empty = not (state.get("cart") or {}).get("items")
        if intent == "edit" and cart_empty and policy.nothing_to_edit(request):
            # "make it two" with nothing in the cart: ask, don't let the model invent a dish (F18)
            return {"route": "ask", "draft": t(_lang(state), "nothing_to_edit")}
        if intent != "order":
            return {"route": "act"}
        if question := policy.find_conflict(profile, request):
            return {"route": "ask", "draft": question}
        if policy.is_vague(request, cart_empty=cart_empty):
            body = await runtime.context.tools.call("get_usuals", {})
            top = (body.get("data") or {}).get("usuals") or [] if body["ok"] else []
            if top:  # "order something": offer the usual alongside the question
                lang = _lang(state)
                line = render.usual_line(top[0], lang)
                offer = t(lang, "vague_question") + t(lang, "vague_with_usual", line=line)
                return {"route": "ask", "draft": offer, "usual_options": top[:1]}
            # no usual: open with what suits the hour and the weather (it only re-ranks safe dishes)
            lang = _lang(state)
            picks = await runtime.context.tools.call("get_suggestions", {})
            pick = render.suggestion_line(picks.get("data") or {} if picks["ok"] else {}, lang)
            extra = t(lang, "vague_with_suggestion", line=pick) if pick else ""
            return {"route": "ask", "draft": t(lang, "vague_question") + extra}
        if found := await _nothing_matches(runtime.context.tools, request, profile):
            question, drop = found
            return {"route": "ask", "draft": question, "relax_offer": drop}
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
        intent = state["slots"].get("intent")
        # the cart changes only when the user asked for food or a change, or answered Genie's
        # question; "something nice" read as chitchat can't fill a cart (F14)
        may_write = intent in {"order", "edit"} or _mode(state) in {
            Mode.CLARIFYING,
            Mode.AWAITING_CONFIRMATION,
        }
        offered = tools.for_model(allow_cancel=intent == "cancel", allow_cart=may_write)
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
        start, calls, draft, nudged = len(tools.trace), 0, "", False
        while True:
            try:
                ai: AIMessage = await model.ainvoke(messages)
            except ModelUnavailable:  # every model in the chain is out of quota or down
                draft = t(_lang(state), "busy")
                break
            messages.append(ai)
            if not ai.tool_calls:
                draft = _text(ai.content).strip()
                wrote = any(c.name in CART_WRITES and c.outcome == "ok" for c in tools.trace[start:])
                if wrote or not policy.claims_cart_change(draft):
                    break
                if nudged:  # said it changed the cart twice without doing it (F18)
                    draft = t(_lang(state), "not_added")
                    break
                nudged = True
                messages.append(HumanMessage(CLAIM_NUDGE))
                continue
            if calls >= MAX_TOOL_CALLS_PER_TURN:
                draft = t(_lang(state), "too_many_calls")
                break
            for call in ai.tool_calls:
                calls += 1
                name, args = call["name"], dict(call["args"])
                if name not in allowed:
                    tools.record(ToolCall(name, args, "REFUSED", 0, "model"))
                    content = (
                        f"{name} is not available to you. Orders are placed only after the user "
                        "confirms the summary Twiggy shows them."
                        if name in NEVER_FOR_MODEL
                        else f"{name} is not available: the user hasn't asked to order or change "
                        "anything yet. Ask what they would like, or suggest options."
                    )
                    messages.append(ToolMessage(content, tool_call_id=call["id"], status="error"))
                    continue
                body = await tools.call(name, with_limits(name, args, request), by="model")
                messages.append(ToolMessage(for_model_json(body), tool_call_id=call["id"]))
        turn = tools.trace[start:]
        changed = any(c.name in CART_WRITES and c.outcome == "ok" for c in turn)
        return {"draft": draft, "cart_changed": changed, "over_limit": _refused_edit(turn, state)}

    async def usual(state: GenieState, runtime: Rt) -> dict[str, Any]:
        """ "The usual": one that can be ordered now goes straight to the cart and a summary
        (the usual yes gate still decides); several get one question; none, an explanation."""
        body = await runtime.context.tools.call("get_usuals", {})
        data = body.get("data") or {} if body["ok"] else {}
        found, skipped = data.get("usuals") or [], data.get("skipped") or []
        named = policy.usual_named(_last(state, HumanMessage) or "", found) if len(found) > 1 else None
        if len(found) == 1 or named:  # one usual, or the message names one ("from Sweet Corner")
            return {"route": "fill", "usual_choice": named or found[0]}
        asked = {"clarify_count_this_request": state.get("clarify_count_this_request", 0) + 1}
        if found:
            return {
                "route": "end",
                "usual_options": found,
                **asked,
                **_say(render.usual_choice_message(found, _lang(state)), mode=Mode.CLARIFYING.value),
            }
        none = render.no_usual_message(skipped, _lang(state))
        return {"route": "end", **asked, **_say(none, mode=Mode.CLARIFYING.value)}

    async def fill_usual(state: GenieState, runtime: Rt) -> dict[str, Any]:
        """Put the chosen usual in a fresh cart, with this request's limits, then preview."""
        tools, chosen = runtime.context.tools, state.get("usual_choice") or {}
        name = chosen.get("restaurant_name", "")
        had_items = bool((state.get("cart") or {}).get("items"))
        for n, item in enumerate(chosen.get("items") or []):
            args = {"dish_id": item["dish_id"], "qty": item["qty"], "replace_cart": n == 0}
            limited = with_limits("add_to_cart", args, state.get("request") or {})
            body = await tools.call("add_to_cart", limited)
            if not body["ok"]:
                if n > 0:  # don't leave half a usual in the cart
                    await tools.call("clear_cart", {})
                reason = str(body["error"].get("message") or "it was refused")
                return {
                    "route": "end",
                    "usual_choice": None,
                    **_say(
                        t(_lang(state), "usual_failed", restaurant=name, reason=reason),
                        mode=Mode.BROWSING.value,
                    ),
                }
        lang = _lang(state)
        draft = t(lang, "usual_lead", restaurant=name) + (t(lang, "usual_replaced") if had_items else "")
        return {"route": "preview", "draft": draft, "usual_choice": None, "cart_changed": True}

    async def respond(state: GenieState) -> dict[str, Any]:
        mode = _mode(state)
        text = state.get("draft") or t(_lang(state), "okay")
        if mode == Mode.AWAITING_CONFIRMATION:
            text += "\n\n" + t(_lang(state), "still_waiting")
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
                (lead + note).strip() or t(_lang(state), "cart_empty"),
                mode=Mode.BROWSING.value,
                pending_confirmation_id=None,
                pending_preview=None,
            )
        p = body["data"]
        known = {**(state.get("request") or {}), **(state.get("profile") or {})}
        lead = render.strip_echo(lead)  # a copied summary would show twice (F13)
        if lead and render.contradicts(lead, p, known):  # the model got a number wrong (F12)
            lead = ""
        lead = f"{lead}\n\n" if lead else ""
        return _say(
            lead + render.preview_message(p, state.get("profile") or {}, _lang(state)),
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
                    **_say(render.second_ask_message(p, state.get("profile") or {}, _lang(state))),
                }
            return {"route": "place"}
        if reply == Reply.NO:
            return {
                "route": "end",
                **_say(
                    t(_lang(state), "declined"),
                    mode=Mode.BROWSING.value,
                    pending_confirmation_id=None,
                    pending_preview=None,
                ),
            }
        wants_change = slots.get("is_confirmation") == "edit" or slots.get("intent") in {"edit", "order"}
        if slots.get("is_confirmation") in {"yes", "no"} and not wants_change:
            return {"route": "end", **_say(t(_lang(state), "reask"))}  # an answer, but not a clear one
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
            return {"route": "end", **_say(t(_lang(state), "reask"))}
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
                **_say(render.placed_message(order, _lang(state)), mode=Mode.PLACED.value),
            }
        error = body["error"]
        if error.get("code") in OUT_OF_DATE:
            return {
                "route": "preview",
                "draft": render.stale_message(error, _lang(state)),
                **cleared,
            }
        return {"route": "end", **cleared, **_say(render.error_message(error), mode=Mode.BROWSING.value)}

    async def over_limit(state: GenieState) -> dict[str, Any]:
        """An edit broke the ₹ limit. Raise it if the user already said a high enough number in
        their own words; otherwise offer the exact total and wait for their answer."""
        ol = state["over_limit"] or {}
        wanted = (state.get("request") or {}).get("max_total_rupees")
        saved = ((state.get("cart") or {}).get("constraints") or {}).get("max_total")
        total = ol.get("total")
        if wanted and saved and wanted > saved and (total is None or wanted >= total):
            return {"route": "raise", "raise_to": float(wanted)}
        return {"route": "offer"}

    async def offer(state: GenieState) -> dict[str, Any]:
        ol = state["over_limit"] or {}
        limit = ((state.get("cart") or {}).get("constraints") or {}).get("max_total") or (
            state.get("request") or {}
        ).get("max_total_rupees")
        return _say(
            render.limit_offer_message(ol.get("total"), limit, _lang(state)),
            mode=Mode.LIMIT_OFFER.value,
            limit_offer={"amount": ol.get("total"), "limit": limit, "redo": ol.get("call")},
            pending_confirmation_id=None,  # the old summary is withdrawn: a bare yes can't place it
            pending_preview=None,
            acks_needed=[],
            yes_count=0,
        )

    async def limit_gate(state: GenieState) -> dict[str, Any]:
        text = _last(state, HumanMessage) or ""
        reply, slots = classify(text), state["slots"]
        offered = state.get("limit_offer") or {}
        new = slots.get("max_total_rupees") if slots.get("raises_limit") else None
        if new is None and (reply == Reply.YES or slots.get("raises_limit")):
            new = offered.get("amount")
        done: dict[str, Any] = {"limit_offer": None, "over_limit": {"call": offered.get("redo")}}
        if new:
            request = {**(state.get("request") or {}), "max_total_rupees": float(new)}
            return {"route": "raise", "raise_to": float(new), "request": request, **done}
        if reply == Reply.NO or any(w in text.lower() for w in KEEP_WORDS):
            return {"route": "keep", "draft": t(_lang(state), "kept"), **done}
        return {"route": "act", "mode": Mode.BROWSING.value, **done}

    async def raise_limit(state: GenieState, runtime: Rt) -> dict[str, Any]:
        """Rebuild the cart under the new limit (the server's saved limit only tightens, so the
        cart is cleared and refilled), redo the refused edit, then preview."""
        tools = runtime.context.tools
        new = float(state["raise_to"] or 0)
        cart = await tools.call("view_cart", {})
        data = cart["data"] if cart["ok"] else {}
        saved = data.get("constraints") or {}
        request = state.get("request") or {}
        limits = {
            **request,
            "avoid_allergens": sorted(
                {*(request.get("avoid_allergens") or []), *(saved.get("avoid_allergens") or [])}
            ),
            "diet": stricter_diet(request.get("diet"), saved.get("diet")),
            "max_eta_min": min(
                [v for v in (request.get("max_eta_min"), saved.get("max_eta_min")) if v], default=None
            ),
            "max_total_rupees": new,
        }
        items = [(i["dish_id"], i["qty"]) for i in data.get("items") or []]
        await tools.call("clear_cart", {})
        for dish_id, qty in items:
            body = await tools.call(
                "add_to_cart", with_limits("add_to_cart", {"dish_id": dish_id, "qty": qty}, limits)
            )
            if not body["ok"]:
                return {
                    "route": "end",
                    "request": limits,
                    **_say(
                        t(_lang(state), "rebuild_failed", error=render.error_message(body["error"])),
                        mode=Mode.BROWSING.value,
                    ),
                }
        redo = (state.get("over_limit") or {}).get("call")
        draft = t(_lang(state), "limit_raised", amount=render.rupees(new))
        if redo:  # without the old cap Genie added to it, which would only refuse it again
            args = {k: v for k, v in redo["args"].items() if k != "max_total"}
            body = await tools.call(redo["name"], with_limits(redo["name"], args, limits))
            if not body["ok"] and body["error"].get("code") == "OVER_BUDGET":
                total = _total_of(body["error"])
                return {
                    "route": "offer",
                    "request": limits,
                    "cart": (await tools.call("view_cart", {}))["data"],
                    "over_limit": {"call": redo, "total": total},
                }
            if not body["ok"]:
                draft += t(_lang(state), "redo_failed", error=render.error_message(body["error"]))
        return {"route": "preview", "request": limits, "draft": draft, "limit_offer": None}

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
    g.add_node("over_limit", over_limit)
    g.add_node("offer", offer)
    g.add_node("limit_gate", limit_gate)
    g.add_node("raise_limit", raise_limit)
    g.add_node("usual", usual)
    g.add_node("fill_usual", fill_usual)

    g.add_edge(START, "extract")
    g.add_conditional_edges("extract", lambda s: s["route"], {"read": "merge_profile", "busy": END})
    g.add_edge("merge_profile", "policy")
    g.add_conditional_edges(
        "policy",
        lambda s: s["route"],
        {
            "ask": "clarify",
            "act": "tool_loop",
            "confirm": "confirm_gate",
            "limit": "limit_gate",
            "usual": "usual",
            "fill": "fill_usual",
        },
    )
    g.add_conditional_edges("usual", lambda s: s["route"], {"fill": "fill_usual", "end": END})
    g.add_conditional_edges("fill_usual", lambda s: s["route"], {"preview": "preview", "end": END})
    g.add_edge("clarify", END)
    g.add_conditional_edges(
        "tool_loop",
        lambda s: (
            "over_limit" if s.get("over_limit") else ("preview" if s.get("cart_changed") else "respond")
        ),
        ["over_limit", "preview", "respond"],
    )
    g.add_conditional_edges("over_limit", lambda s: s["route"], {"raise": "raise_limit", "offer": "offer"})
    g.add_edge("offer", END)
    g.add_conditional_edges(
        "limit_gate", lambda s: s["route"], {"raise": "raise_limit", "keep": "preview", "act": "tool_loop"}
    )
    g.add_conditional_edges(
        "raise_limit", lambda s: s["route"], {"preview": "preview", "offer": "offer", "end": END}
    )
    g.add_edge("respond", END)
    g.add_edge("preview", END)
    g.add_conditional_edges(
        "confirm_gate", lambda s: s["route"], {"place": "place", "act": "tool_loop", "end": END}
    )
    g.add_conditional_edges("place", lambda s: s["route"], {"preview": "preview", "end": END})
    return g.compile(checkpointer=checkpointer)


async def _nothing_matches(
    tools: TwiggyTools, request: dict[str, Any], profile: dict[str, Any]
) -> tuple[str, str | None] | None:
    """None if the request's hard limits find something; else the one clarifying question,
    and the limit it offers to drop (None when no single limit helps). A refused search (say,
    an unknown cuisine word) asks nothing: the tool loop explains it."""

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
                return policy.relax_question(request, drop, hit, profile), drop
    except Refused:
        return None
    return policy.relax_question(request, None, None, profile), None


async def run_turn(graph: Any, tools: TwiggyTools, thread_id: str, text: str) -> str:
    """One user message through the graph; Genie's reply."""
    out = await graph.ainvoke(
        {"messages": [HumanMessage(text)]},
        {"configurable": {"thread_id": thread_id}},
        context=GenieContext(tools=tools),
    )
    return _text(out["messages"][-1].content)


def _total_of(error: dict[str, Any]) -> float | None:
    """The would-be total in the server's OVER_BUDGET message ("the total would be ₹544, ...")."""
    m = _TOTAL.search(str(error.get("message") or ""))
    return float(m.group(1).replace(",", "")) if m else None


def _refused_edit(turn: list[ToolCall], state: GenieState) -> dict[str, Any] | None:
    """This turn's edit of an existing cart that the server refused for the ₹ limit, if the
    model didn't change the cart some other way afterwards. A new order that doesn't fit is
    left to the model (it should pick something cheaper, not ask to raise the user's limit)."""
    if not ((state.get("cart") or {}).get("items")):
        return None
    for i in range(len(turn) - 1, -1, -1):
        c = turn[i]
        if c.name in CART_WRITES and c.outcome == "ok":
            return None
        if c.name in {"update_cart_item", "add_to_cart"} and c.outcome == "OVER_BUDGET":
            if c.args.get("replace_cart"):
                return None
            return {"call": {"name": c.name, "args": dict(c.args)}, "total": _total_of(c.error or {})}
    return None
