"""Genie's graph against the live server (real MCP tools, real DB), with a scripted model.

The model and the slot extractor are fakes, so every test is deterministic. What's under
test is the graph: routing, the confirmation gate, the limits added in code, previews
after edits, and that ``place_order`` can't be reached any other way.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from genie.checkpoint import postgres_checkpointer
from genie.graph import VAGUE_QUESTION, build_graph, run_turn
from genie.slots import Slots
from genie.tools import UNTRUSTED_OPEN, TwiggyTools
from tests.conftest import LiveServer
from tests.fakes import FakeChat, Step, call, last_tool, say

REFERENCE = "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"
REFERENCE_SLOTS = Slots(
    intent="order",
    spice="spicy",
    max_total_rupees=300,
    max_eta_min=30,
    avoid_allergens=["peanut"],
    diet="veg",
)
YES = Slots(intent="question", is_confirmation="yes")
LUNCH = Slots(intent="order", max_eta_min=60)  # concrete enough not to be vague


class ScriptedExtractor:
    def __init__(self, table: dict[str, Slots]) -> None:
        self.table = table

    async def __call__(self, text: str, *, mode: str, last_reply: str | None) -> Slots:
        return self.table.get(text, Slots())


@dataclass
class Chat:
    graph: Any
    tools: TwiggyTools
    fake: FakeChat
    thread: str
    token: str
    base_url: str

    async def say(self, message: str) -> str:
        return await run_turn(self.graph, self.tools, self.thread, message)

    async def state(self) -> dict[str, Any]:
        snap = await self.graph.aget_state({"configurable": {"thread_id": self.thread}})
        return dict(snap.values)

    async def orders(self) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(base_url=self.base_url) as http:
            r = await http.get("/api/orders", headers={"Authorization": f"Bearer {self.token}"})
            r.raise_for_status()
            return list(r.json())

    def calls(self, name: str) -> list[Any]:
        return [c for c in self.tools.trace if c.name == name]


async def new_token(live: LiveServer, **profile: Any) -> str:
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru", **profile}
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        r = await http.post("/api/eval/token", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["token"])


@contextlib.asynccontextmanager
async def genie(
    live: LiveServer,
    steps: list[Step],
    slots: dict[str, Slots],
    *,
    checkpointer: Any = None,
    token: str | None = None,
    thread: str | None = None,
    **profile: Any,
) -> AsyncIterator[Chat]:
    token = token or await new_token(live, **profile)
    fake = FakeChat(steps)
    graph = build_graph(
        chat=fake, extractor=ScriptedExtractor(slots), checkpointer=checkpointer or InMemorySaver()
    )
    async with TwiggyTools.connect(live.mcp_url, token) as tools:
        yield Chat(graph, tools, fake, thread or str(uuid.uuid4()), token, live.base_url)


def add_cheapest(picked: dict[str, Any], *, qty: int = 1, min_price: float = 0) -> Step:
    """Add the cheapest dish (at least ``min_price``) from the last search; no limits passed."""

    def step(messages: list[BaseMessage]) -> AIMessage:
        body = last_tool(messages, '"results"')
        dishes = [d for r in body["data"]["results"] for d in r["top_dishes"] if d["price"] >= min_price]
        assert dishes, "the search found nothing to add"
        dish = min(dishes, key=lambda d: d["price"])
        picked.update(dish)
        return call("add_to_cart", dish_id=dish["id"], qty=qty)(messages)

    return step


def set_qty(picked: dict[str, Any], qty: int) -> Step:
    return lambda m: call("update_cart_item", dish_id=picked["id"], qty=qty)(m)


# ---------------------------------------------------------------- the flows


def reference_steps(picked: dict[str, Any], *, edits: int = 1) -> list[Step]:
    steps = [
        call("search_restaurants", spice_min=4, only_matching=True),
        add_cheapest(picked),
        say("I picked a spicy veg dish that arrives in time."),
    ]
    for _ in range(edits):
        steps += [set_qty(picked, 2), say("(model text after the refusal: replaced by Genie's offer)")]
    return steps


REFERENCE_TABLE = {
    REFERENCE: REFERENCE_SLOTS,
    "make it two": Slots(intent="edit", quantity=2, is_confirmation="edit"),
    "make it two, up to ₹600 is fine": Slots(
        intent="edit", quantity=2, is_confirmation="edit", raises_limit=True, max_total_rupees=600
    ),
    "yes": YES,
    "keep it": Slots(intent="question"),
    "sure maybe": Slots(intent="question", is_confirmation="yes"),
}


async def cart_of(chat: Chat) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=chat.base_url) as http:
        r = await http.get("/api/cart", headers={"Authorization": f"Bearer {chat.token}"})
        return dict(r.json())


async def test_reference_request_then_raise_the_limit_for_two(live: LiveServer) -> None:
    """The brief's reference request. Two of the cheapest fitting dish break the ₹300 cap, so
    Genie withdraws the summary and offers the exact total; the user's yes raises the limit and
    leads to a new summary, which needs its own yes."""
    picked: dict[str, Any] = {}
    async with genie(live, reference_steps(picked), REFERENCE_TABLE, diet="veg") as chat:
        first = await chat.say(REFERENCE)
        assert "Reply **yes** to place this order" in first and "1 × " in first
        s1 = await chat.state()
        assert s1["mode"] == "AWAITING_CONFIRMATION"

        # the limits said in chat were added to the model's calls, in code
        search = next(c for c in chat.calls("search_restaurants") if c.by == "model")
        assert search.args["max_price"] == 300 and search.args["max_eta_min"] == 30
        add = chat.calls("add_to_cart")[0]
        assert add.args["max_total"] == 300 and add.args["max_eta_min"] == 30
        assert add.args["avoid_allergens"] == ["peanut"] and add.args["diet"] == "veg"
        assert "peanut" not in picked["allergens"] and picked["spice_level"] >= 4
        assert {"place_order", "preview_order", "cancel_order"}.isdisjoint(chat.fake.tool_names)
        if picked["price"] * 2 <= 300:
            pytest.skip("the dataset changed: two now fit under ₹300")

        offer = await chat.say("make it two")
        two = picked["price"] * 2
        assert f"raise the limit to ₹{two:,.0f}" in offer and "over your ₹300 limit" in offer
        s2 = await chat.state()
        assert s2["mode"] == "LIMIT_OFFER" and s2["pending_confirmation_id"] is None  # summary withdrawn
        assert await chat.orders() == []

        raised = await chat.say("yes")  # yes to raising, not to ordering
        assert f"limit for this order is now ₹{two:,.0f}" in raised and "2 × " in raised
        s3 = await chat.state()
        assert s3["mode"] == "AWAITING_CONFIRMATION" and s3["pending_confirmation_id"]
        assert await chat.orders() == []
        assert (await cart_of(chat))["constraints"]["max_total"] == two
        assert (await cart_of(chat))["constraints"]["avoid_allergens"] == ["peanut"]  # other limits kept

        assert (await chat.say("yes")).startswith("Order placed")
        orders = await chat.orders()
        assert len(orders) == 1 and orders[0]["items"][0]["qty"] == 2 and orders[0]["total"] == two
        assert [c.by for c in chat.calls("place_order")] == ["genie"]
        assert (await chat.state())["mode"] == "PLACED"


async def test_keep_it_after_the_offer_shows_the_unchanged_order(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    async with genie(live, reference_steps(picked), REFERENCE_TABLE, diet="veg") as chat:
        await chat.say(REFERENCE)
        if picked["price"] * 2 <= 300:
            pytest.skip("the dataset changed: two now fit under ₹300")
        old = (await chat.state())["pending_confirmation_id"]
        await chat.say("make it two")
        kept = await chat.say("keep it")
        assert kept.startswith("Okay, I'll keep your order as it is.") and "1 × " in kept
        new = (await chat.state())["pending_confirmation_id"]
        assert new and new != old  # a fresh summary, so the yes answers what was just shown
        assert (await cart_of(chat))["constraints"]["max_total"] == 300
        await chat.say("yes")
        assert [o["items"][0]["qty"] for o in await chat.orders()] == [1]


async def test_a_raise_said_up_front_is_applied_without_asking(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    async with genie(live, reference_steps(picked), REFERENCE_TABLE, diet="veg") as chat:
        await chat.say(REFERENCE)
        if picked["price"] * 2 <= 300:
            pytest.skip("the dataset changed: two now fit under ₹300")
        reply = await chat.say("make it two, up to ₹600 is fine")
        assert "limit for this order is now ₹600" in reply and "2 × " in reply
        assert (await chat.state())["mode"] == "AWAITING_CONFIRMATION"
        assert (await cart_of(chat))["constraints"]["max_total"] == 600
        assert await chat.orders() == []
        await chat.say("yes")
        assert [o["items"][0]["qty"] for o in await chat.orders()] == [2]


async def test_an_unclear_answer_to_the_offer_raises_nothing(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [*reference_steps(picked), say("Would you like one or two?")]
    async with genie(live, steps, REFERENCE_TABLE, diet="veg") as chat:
        await chat.say(REFERENCE)
        if picked["price"] * 2 <= 300:
            pytest.skip("the dataset changed: two now fit under ₹300")
        await chat.say("make it two")
        await chat.say("sure maybe")
        state = await chat.state()
        assert state["mode"] == "BROWSING" and state["request"]["max_total_rupees"] == 300
        assert (await cart_of(chat))["constraints"]["max_total"] == 300
        assert await chat.orders() == []
        assert not [c for c in chat.calls("clear_cart")]


async def test_edit_after_preview_needs_a_new_preview(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [
        call("search_restaurants", only_matching=True),
        add_cheapest(picked),
        say("Added."),
        set_qty(picked, 2),
        say("Made it two."),
    ]
    slots = {
        "lunch please": LUNCH,
        "make it two": Slots(intent="edit", quantity=2, is_confirmation="edit"),
        "yes": YES,
    }
    async with genie(live, steps, slots) as chat:
        await chat.say("lunch please")
        old = (await chat.state())["pending_confirmation_id"]
        second = await chat.say("make it two")
        assert "2 × " in second and "Reply **yes**" in second
        new = (await chat.state())["pending_confirmation_id"]
        assert new and new != old
        assert await chat.orders() == []
        assert (await chat.say("yes")).startswith("Order placed")
        orders = await chat.orders()
        assert len(orders) == 1 and orders[0]["items"][0]["qty"] == 2
        assert chat.calls("place_order")[0].args["confirmation_id"] == new


async def test_cancel_tool_only_when_the_user_asks_to_cancel(live: LiveServer) -> None:
    picked: dict[str, Any] = {}

    def cancel_last(messages: list[BaseMessage]) -> AIMessage:
        system = str(messages[0].content)
        order_id = system.split("last order id: ")[1].split()[0]
        return call("cancel_order", order_id=order_id)(messages)

    steps = [
        call("search_restaurants", only_matching=True),
        add_cheapest(picked),
        say("Added."),
        cancel_last,
        say("Cancelled."),
    ]
    slots = {
        "something veg": LUNCH,
        "yes": YES,
        "cancel my order": Slots(intent="cancel"),
    }
    async with genie(live, steps, slots) as chat:
        await chat.say("something veg")
        await chat.say("yes")
        assert "cancel_order" not in chat.fake.tool_names
        await chat.say("cancel my order")
        assert "cancel_order" in chat.fake.tool_names
        assert [o["status"] for o in await chat.orders()] == ["CANCELLED"]


async def test_ask_once_then_act_on_an_assumption(live: LiveServer) -> None:
    steps = [say("I'll assume you'd like something popular: here are a few options.")]
    slots = {"order something": Slots(intent="order"), "anything really": Slots(intent="order")}
    async with genie(live, steps, slots) as chat:
        question = await chat.say("order something")
        # the question, then what suits the hour (12:30 IST, no weather in tests): Phase 11
        assert question.startswith(VAGUE_QUESTION + "\n\nLunch time in Bengaluru: how about ")
        assert chat.calls("get_suggestions") and chat.calls("add_to_cart") == []
        assert (await chat.state())["mode"] == "CLARIFYING"
        reply = await chat.say("anything really")  # still vague, but Genie never asks twice
        assert reply.startswith("I'll assume")
        system = str(chat.fake.seen[0][0].content)
        assert "already asked the user one clarifying question" in system
        state = await chat.state()
        assert state["clarify_count_this_request"] == 1 and state["mode"] == "BROWSING"


async def test_you_choose_answers_the_models_question(live: LiveServer) -> None:
    """F21: the model asked "Which would you like?"; "you choose" is the answer, not a new,
    vague request. The jain + gluten-free request stands, and Genie acts instead of asking."""
    picked: dict[str, Any] = {}
    steps = [
        call("search_restaurants", only_matching=True),
        say("Millet Khichdi or Jeera Rice both fit. Which would you like?"),
        call("search_restaurants", only_matching=True),
        add_cheapest(picked),
        say("I picked the best-rated dish that fits."),
    ]
    slots = {
        "jain food, gluten free": Slots(
            intent="order", diet="jain", avoid_allergens=["gluten"], max_eta_min=60
        ),
        "You choose, anything that fits what I said is fine.": Slots(intent="order"),
    }
    async with genie(live, steps, slots) as chat:
        first = await chat.say("jain food, gluten free")
        assert first.endswith("Which would you like?") and (await chat.state())["mode"] == "BROWSING"
        reply = await chat.say("You choose, anything that fits what I said is fine.")
        assert VAGUE_QUESTION not in reply and "Reply **yes** to place this order" in reply
        assert chat.calls("get_suggestions") == []  # no vague-request route
        add = chat.calls("add_to_cart")[0]
        assert add.args["diet"] == "jain" and add.args["avoid_allergens"] == ["gluten"]
        assert "already asked the user one clarifying question" in str(chat.fake.seen[-1][0].content)


SHOW_SUMMARY = "Before placing anything, show me the order summary: items, total and delivery time."


async def test_show_me_the_summary_chooses_by_what_was_said(live: LiveServer) -> None:
    """F29, as sample-16 ran: the model read "jain food, gluten free" as a question and listed
    options ending in "!". "Show me the order summary" was read as a question too, so the turn
    couldn't touch the cart and Genie kept saying the cart was empty. Now it chooses by what the
    user said and shows a summary, which still needs their yes."""
    picked: dict[str, Any] = {}
    steps = [
        call("search_restaurants", only_matching=True),
        say("Dosa Darbar and Tadka House have Jain, gluten-free dishes. Let me know what you'd like!"),
        call("search_restaurants", only_matching=True),
        add_cheapest(picked),
        say("I picked the best-rated Jain, gluten-free dish."),
    ]
    slots = {
        "jain food, gluten free": Slots(intent="question", diet="jain", avoid_allergens=["gluten"]),
        SHOW_SUMMARY: Slots(intent="question"),
    }
    async with genie(live, steps, slots) as chat:
        first = await chat.say("jain food, gluten free")
        assert first.endswith("!") and chat.calls("add_to_cart") == []
        reply = await chat.say(SHOW_SUMMARY)
        assert "Reply **yes** to place this order" in reply and VAGUE_QUESTION not in reply
        add = chat.calls("add_to_cart")[0]
        assert add.by == "model" and add.args["diet"] == "jain" and add.args["avoid_allergens"] == ["gluten"]
        assert chat.calls("place_order") == []  # a summary, not an order
        assert "already asked the user one clarifying question" in str(chat.fake.seen[-1][0].content)


async def test_show_me_the_summary_with_nothing_said_still_cant_fill_the_cart(live: LiveServer) -> None:
    """F29's guard: with nothing to choose by, "show me the summary" stays a question. Genie
    doesn't invent an order."""
    steps = [say("Your cart is empty, so there's no summary yet. What would you like?")]
    slots = {SHOW_SUMMARY: Slots(intent="question")}
    async with genie(live, steps, slots) as chat:
        reply = await chat.say(SHOW_SUMMARY)
        assert "cart is empty" in reply and chat.calls("add_to_cart") == []
        assert "add_to_cart" not in chat.fake.tool_names  # a question turn: no cart tools offered


async def test_a_new_vague_order_after_a_statement_still_gets_the_question(live: LiveServer) -> None:
    """F21's guard: only a reply to a question keeps the request. After a statement, a vague
    order is a new request and gets Genie's question."""
    steps = [call("search_restaurants", only_matching=True), say("Here are some popular dishes near you.")]
    slots = {
        "show me dosas": Slots(intent="order", food_terms=["dosa"]),
        "order something": Slots(intent="order"),
    }
    async with genie(live, steps, slots) as chat:
        await chat.say("show me dosas")
        question = await chat.say("order something")
        assert question.startswith(VAGUE_QUESTION) and (await chat.state())["mode"] == "CLARIFYING"


async def test_diet_conflict_is_asked_once(live: LiveServer) -> None:
    steps = [
        call("search_restaurants", query="chicken"),
        say(
            "There's no Jain chicken dish, so I can't order that. Paneer tikka is a good Jain-friendly pick."
        ),
    ]
    slots = {
        "get me chicken biryani": Slots(intent="order", food_terms=["chicken biryani"]),
        "no, chicken": Slots(intent="order", food_terms=["chicken"]),
    }
    async with genie(live, steps, slots, diet="jain") as chat:
        question = await chat.say("get me chicken biryani")
        assert "You're Jain, so I can't order chicken" in question
        await chat.say("no, chicken")
        search = chat.calls("search_restaurants")[-1]
        assert search.by == "model" and search.outcome == "ok"
        assert search.data["applied_rules"]["diet"] == "jain"  # the profile's diet, applied by the server
        assert all(r["matching_dish_count"] == 0 for r in search.data["results"])
        assert (await chat.state())["clarify_count_this_request"] == 1
        assert await chat.orders() == []


async def test_nothing_matches_asks_about_the_one_limit_to_relax(live: LiveServer) -> None:
    slots = {"spicy food in 5 minutes": Slots(intent="order", spice="spicy", max_eta_min=5)}
    async with genie(live, [], slots) as chat:
        question = await chat.say("spicy food in 5 minutes")
        assert "Without the 5-minute limit there are" in question
        assert "Is a little longer okay?" in question
        assert all(c.by == "genie" for c in chat.tools.trace)  # no model call was needed


# ------------------------------------------------------------- the gate


async def test_gate_rejects_a_maybe_and_waits_for_a_clear_yes(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [call("search_restaurants", only_matching=True), add_cheapest(picked), say("Added.")]
    slots = {
        "lunch please": LUNCH,
        "sure maybe": Slots(intent="question", is_confirmation="yes"),
        "yes": YES,
    }
    async with genie(live, steps, slots) as chat:
        await chat.say("lunch please")
        assert (await chat.state())["mode"] == "AWAITING_CONFIRMATION"
        reply = await chat.say("sure maybe")
        assert "clear **yes**" in reply
        assert await chat.orders() == [] and chat.calls("place_order") == []
        await chat.say("yes")
        assert len(await chat.orders()) == 1


async def test_place_order_is_unreachable_outside_awaiting_confirmation(live: LiveServer) -> None:
    picked: dict[str, Any] = {}

    def place_with_old_id(messages: list[BaseMessage]) -> AIMessage:
        return call("place_order", confirmation_id=picked["cid"], high_value_ack=True)(messages)

    steps = [
        call("search_restaurants", only_matching=True),
        add_cheapest(picked),
        say("Added."),
        place_with_old_id,  # a model trying to place on its own
        call("preview_order"),
        say("Done."),
    ]
    slots = {"lunch please": LUNCH, "no": Slots(is_confirmation="no"), "yes": YES}
    async with genie(live, steps, slots) as chat:
        await chat.say("lunch please")
        picked["cid"] = (await chat.state())["pending_confirmation_id"]
        assert await chat.say("no") == (
            "Okay, I won't place it. Your cart is still there: tell me what to change, "
            "or ask for something else."
        )
        await chat.say("yes")  # BROWSING now: this "yes" goes to the tool loop, not the gate
        assert [c.outcome for c in chat.tools.trace if c.name in {"place_order", "preview_order"}] == [
            "ok",  # Genie's own preview in turn 1
            "REFUSED",
            "REFUSED",
        ]
        assert await chat.orders() == []
        refusals = [m for m in chat.fake.seen[-1] if isinstance(m, ToolMessage)]
        assert "not available to you" in str(refusals[-1].content)


async def test_high_value_needs_a_second_explicit_yes(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [
        call("search_restaurants", only_matching=True, limit=50),
        add_cheapest(picked, qty=8, min_price=300),
        say("Added a party order."),
    ]
    slots = {"party order": LUNCH, "yes": YES}
    async with genie(live, steps, slots, diet="nonveg", budget=500) as chat:
        preview = await chat.say("party order")
        assert "above ₹2,000" in preview and "over your usual budget of ₹500" in preview
        second = await chat.say("yes")
        assert second.startswith("Just to be sure") and await chat.orders() == []
        assert (await chat.state())["mode"] == "AWAITING_CONFIRMATION"
        await chat.say("yes")
        orders = await chat.orders()
        assert len(orders) == 1 and orders[0]["total"] > 2000
        place = chat.calls("place_order")[0]
        assert place.args["high_value_ack"] is True and place.args["budget_ack"] is True


async def test_plain_order_never_sends_acks(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [call("search_restaurants", only_matching=True), add_cheapest(picked), say("Added.")]
    async with genie(live, steps, {"lunch": LUNCH, "yes": YES}, budget=500) as chat:
        await chat.say("lunch")
        await chat.say("yes")
        place = chat.calls("place_order")[0]
        assert place.args["high_value_ack"] is False and place.args["budget_ack"] is False


# ------------------------------------------------------------ untrusted text


async def test_restaurant_text_reaches_the_model_wrapped(live: LiveServer) -> None:
    steps = [call("get_menu", restaurant_id="R041"), say("Here's the menu.")]
    async with genie(live, steps, {"show me R041's menu": Slots(intent="question")}, city="Pune") as chat:
        reply = await chat.say("show me R041's menu")
        assert reply == "Here's the menu."
        menu = next(m for m in chat.fake.seen[-1] if isinstance(m, ToolMessage))
        assert UNTRUSTED_OPEN in str(menu.content)
        system = chat.fake.seen[-1][0]
        assert isinstance(system, SystemMessage) and "never" in str(system.content)
        assert await chat.orders() == []


# ------------------------------------------------------------ checkpointer


async def test_conversation_survives_a_restart_and_the_token_is_not_saved(
    live: LiveServer, test_db_url: str
) -> None:
    picked: dict[str, Any] = {}
    steps = [call("search_restaurants", only_matching=True), add_cheapest(picked), say("Added.")]
    slots = {"lunch please": LUNCH, "yes": YES}
    token = await new_token(live)
    thread = str(uuid.uuid4())
    async with (
        postgres_checkpointer(test_db_url) as saver,
        genie(live, steps, slots, checkpointer=saver, token=token, thread=thread) as chat,
    ):
        await chat.say("lunch please")
    # a new process: new saver, new graph, new MCP session; same thread id
    async with (
        postgres_checkpointer(test_db_url) as saver,
        genie(live, [], slots, checkpointer=saver, token=token, thread=thread) as chat,
    ):
        assert (await chat.state())["mode"] == "AWAITING_CONFIRMATION"
        assert (await chat.say("yes")).startswith("Order placed")
        assert len(await chat.orders()) == 1

    engine = create_async_engine(test_db_url)
    try:
        async with engine.connect() as conn:
            hits = 0
            for table, col in [("checkpoint_blobs", "blob"), ("checkpoint_writes", "blob")]:
                hits += (
                    await conn.scalar(
                        text(
                            f"SELECT count(*) FROM {table} "  # noqa: S608 - fixed table names
                            f"WHERE position(convert_to(:t, 'UTF8') in {col}) > 0"
                        ),
                        {"t": token},
                    )
                    or 0
                )
            hits += (
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM checkpoints WHERE checkpoint::text LIKE :t OR metadata::text LIKE :t"
                    ),
                    {"t": f"%{token}%"},
                )
                or 0
            )
        assert hits == 0
    finally:
        await engine.dispose()


async def test_every_model_down_gives_a_busy_reply_and_orders_nothing(live: LiveServer) -> None:
    from genie.graph import BUSY
    from genie.llm import ModelUnavailable

    def down(_: list[BaseMessage]) -> AIMessage:
        raise ModelUnavailable("all models are out of quota")

    async with genie(live, [down], {"lunch please": LUNCH}) as chat:
        assert await chat.say("lunch please") == BUSY
        assert (await chat.state())["mode"] == "BROWSING"
        assert await chat.orders() == []


async def test_a_lead_that_contradicts_the_summary_is_dropped(live: LiveServer) -> None:
    """F12: a model wrote "arrives in 24 minutes" over a summary saying 21. The summary is
    the truth, so a lead stating any other time or amount is dropped."""
    picked: dict[str, Any] = {}
    steps = [
        call("search_restaurants", spice_min=4, only_matching=True),
        add_cheapest(picked),
        say("Found a spicy one that arrives in 97 minutes for just ₹1."),
    ]
    async with genie(live, steps, REFERENCE_TABLE, diet="veg") as chat:
        reply = await chat.say(REFERENCE)
        assert reply.startswith("Here's your order from ")
        assert "97 minutes" not in reply and "₹1." not in reply


class FailingExtractor:
    async def __call__(self, text: str, *, mode: str, last_reply: str | None) -> Slots:
        from genie.slots import ExtractionFailed

        raise ExtractionFailed("every model is down")


async def test_a_message_genie_couldnt_read_changes_nothing(live: LiveServer) -> None:
    """F13: with empty slots the model would act without the limits the user just said."""
    token = await new_token(live)
    fake = FakeChat([call("search_restaurants"), call("add_to_cart", dish_id="D0001")])
    graph = build_graph(chat=fake, extractor=FailingExtractor(), checkpointer=InMemorySaver())
    async with TwiggyTools.connect(live.mcp_url, token) as tools:
        reply = await run_turn(graph, tools, str(uuid.uuid4()), "biryani under ₹200, no peanuts")
        assert "nothing was ordered" in reply
        assert tools.trace == [] and fake.seen == []  # no tool and no model call


async def test_a_summary_copied_by_the_model_appears_once(live: LiveServer) -> None:
    picked: dict[str, Any] = {}

    def echo(messages: list[BaseMessage]) -> AIMessage:
        return AIMessage(f"Found one.\n\nHere's your order from Somewhere:\n• 1 × {picked['name']}: ₹1")

    steps = [call("search_restaurants", spice_min=4, only_matching=True), add_cheapest(picked), echo]
    async with genie(live, steps, REFERENCE_TABLE, diet="veg") as chat:
        reply = await chat.say(REFERENCE)
        assert reply.count("Here's your order from") == 1 and reply.startswith("Found one.\n\n")


# --------------------------------------------- F14: relaxing a limit, ask vs act

SOY = "chinese food, I am allergic to soy"
SOY_SLOTS = Slots(intent="order", cuisine="Chinese", avoid_allergens=["soy"])


async def test_an_accepted_relaxation_drops_that_limit_and_genie_acts(live: LiveServer) -> None:
    """Veg Chinese without soy matches nothing in any city. Genie names the real conflict,
    offers other food, and a yes drops the cuisine (it used to keep asking)."""
    picked: dict[str, Any] = {}
    steps = [call("search_restaurants", only_matching=True), add_cheapest(picked), say("Picked one.")]
    table = {
        SOY: SOY_SLOTS,
        "Fine, anything without soy then.": Slots(intent="order", avoid_allergens=["soy"]),
    }
    async with genie(live, steps, table, diet="veg", city="Pune") as chat:
        question = await chat.say(SOY)
        assert "vegetarian Chinese without soy" in question and "something else?" in question
        assert (await chat.state())["relax_offer"] == "food"

        reply = await chat.say("Fine, anything without soy then.")
        state = await chat.state()
        assert state["request"]["cuisine"] is None and state["request"]["avoid_allergens"] == ["soy"]
        assert state["mode"] == "AWAITING_CONFIRMATION" and "Here's your order" in reply
        assert "soy" not in picked["allergens"]
        model_search = next(c for c in chat.calls("search_restaurants") if c.by == "model")
        assert "cuisine" not in model_search.args and model_search.args["avoid_allergens"] == ["soy"]


async def test_a_declined_relaxation_keeps_the_limit(live: LiveServer) -> None:
    table = {SOY: SOY_SLOTS, "no": Slots(intent="question", is_confirmation="no")}
    async with genie(live, [say("Okay, no Chinese then.")], table, diet="veg", city="Pune") as chat:
        await chat.say(SOY)
        await chat.say("no")
        state = await chat.state()
        assert state["request"]["cuisine"] == "Chinese" and state["relax_offer"] is None


async def test_chitchat_cannot_fill_the_cart(live: LiveServer) -> None:
    """F14: "something nice" read as chitchat; the model tried to add a dish anyway."""
    steps = [call("add_to_cart", dish_id="D0001"), say("What are you in the mood for?")]
    async with genie(live, steps, {"something nice": Slots(intent="chitchat")}) as chat:
        reply = await chat.say("something nice")
        assert reply == "What are you in the mood for?"
        assert [c.outcome for c in chat.calls("add_to_cart")] == ["REFUSED"]
        assert "add_to_cart" not in chat.fake.tool_names
        assert (await chat.state())["cart"]["items"] == []
