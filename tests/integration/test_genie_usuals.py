"""Genie and "the usual" (G2), against the live server with real order history.

The slot extractor is scripted and the chat model is a fake that is never needed: the usual
flow is deterministic. Ordering a usual still goes through the same summary and yes gate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from genie.graph import VAGUE_QUESTION
from genie.slots import Slots
from tests.conftest import LiveServer
from tests.integration.test_genie_graph import YES, cart_of, genie, new_token
from tests.integration.test_usuals import DOSA, LUNCH, UPMA, deliver

PANI_PURI = "D2720"  # Urban Junction 109, Bengaluru: ₹92, veg, no peanut
USUAL = Slots(intent="order", references=["the usual"])
TABLE = {
    "the usual": USUAL,
    "get me my usual, under ₹100": Slots(intent="order", references=["my usual"], max_total_rupees=100),
    "order something": Slots(intent="order"),
    "yes": YES,
    "2": Slots(intent="question"),
    "the pani puri one": Slots(intent="order", food_terms=["pani puri"], references=["the pani puri one"]),
}


async def new_orders(chat: Any) -> list[dict[str, Any]]:
    """Orders placed in this chat (the history's orders are all delivered)."""
    return [o for o in await chat.orders() if o["status"] != "DELIVERED"]


async def history(live: LiveServer, token: str, *baskets: dict[str, int]) -> None:
    """Each basket delivered twice, on separate days, before lunchtime today."""
    h = {"Authorization": f"Bearer {token}"}
    days = 1
    async with httpx.AsyncClient(base_url=live.base_url) as c:
        for basket in baskets:
            for _ in range(2):
                await deliver(c, live.app, live.clock, h, basket, LUNCH - timedelta(days=days))
                days += 1
    live.clock.set(LUNCH)


async def regular(live: LiveServer, *baskets: dict[str, int]) -> str:
    token = await new_token(live, allergens=["peanut"], budget=2000)
    await history(live, token, *(baskets or ({DOSA: 2, UPMA: 1},)))
    return token


async def test_the_usual_goes_to_a_summary_and_waits_for_yes(live: LiveServer) -> None:
    token = await regular(live)
    async with genie(live, [], TABLE, token=token) as chat:
        reply = await chat.say("the usual")
        assert reply.startswith("Your usual from Sweet Corner 85?")
        assert "Reply **yes** to place this order" in reply and "2 × Mysore Masala Dosa" in reply
        assert (await chat.state())["mode"] == "AWAITING_CONFIRMATION"
        assert await new_orders(chat) == []  # nothing ordered on "the usual" alone
        assert {(i["dish_id"], i["qty"]) for i in (await cart_of(chat))["items"]} == {(DOSA, 2), (UPMA, 1)}
        assert chat.fake.seen == []  # no model call: the flow is deterministic

        assert (await chat.say("yes")).startswith("Order placed")
        [order] = await new_orders(chat)
        assert {(i["dish_id"], i["qty"]) for i in order["items"]} == {(DOSA, 2), (UPMA, 1)}
        assert [c.by for c in chat.calls("place_order")] == ["genie"]


async def test_several_usuals_get_one_question_then_the_number_picks(live: LiveServer) -> None:
    token = await regular(live, {DOSA: 1}, {PANI_PURI: 2})
    async with genie(live, [], TABLE, token=token) as chat:
        question = await chat.say("the usual")
        assert question.startswith("You have a few usuals:") and "1. " in question and "2. " in question
        assert "Sweet Corner 85" in question and "Urban Junction 109" in question
        state = await chat.state()
        assert state["mode"] == "CLARIFYING" and state["clarify_count_this_request"] == 1
        assert chat.calls("add_to_cart") == []

        second = state["usual_options"][1]
        reply = await chat.say("2")
        assert reply.startswith(f"Your usual from {second['restaurant_name']}?")
        assert (await cart_of(chat))["restaurant"]["id"] == second["restaurant_id"]
        assert await new_orders(chat) == []


async def test_a_name_picks_the_usual(live: LiveServer) -> None:
    token = await regular(live, {DOSA: 1}, {PANI_PURI: 2})
    async with genie(live, [], TABLE, token=token) as chat:
        await chat.say("the usual")
        reply = await chat.say("the pani puri one")
        assert reply.startswith("Your usual from Urban Junction 109?") and "2 × Pani Puri (Large)" in reply


async def test_a_usual_from_a_closed_restaurant_is_explained_not_offered(live: LiveServer) -> None:
    token = await regular(live)
    live.clock.set(datetime(2026, 12, 21, 22, 30, tzinfo=UTC))  # 04:00 IST
    async with genie(live, [], TABLE, token=token) as chat:
        reply = await chat.say("the usual")
        assert "can't be ordered right now" in reply and "opens at 10:00" in reply
        assert "Reply **yes**" not in reply
        assert chat.calls("add_to_cart") == [] and (await cart_of(chat))["items"] == []


async def test_a_usual_with_an_allergen_added_to_the_profile_is_not_offered(live: LiveServer) -> None:
    token = await regular(live)
    async with httpx.AsyncClient(base_url=live.base_url) as c:
        r = await c.put(
            "/api/profile",
            json={"allergens": ["peanut", "gluten"]},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
    async with genie(live, [], TABLE, token=token) as chat:
        reply = await chat.say("the usual")
        assert "can't be ordered right now" in reply and "gluten" in reply
        assert chat.calls("add_to_cart") == []


async def test_no_history_means_no_usual_yet(live: LiveServer) -> None:
    async with genie(live, [], TABLE, allergens=[]) as chat:
        reply = await chat.say("the usual")
        assert reply.startswith("I don't have a usual for you yet")
        assert (await chat.state())["mode"] == "CLARIFYING"


async def test_limits_said_in_chat_still_apply_to_the_usual(live: LiveServer) -> None:
    token = await regular(live)
    async with genie(live, [], TABLE, token=token) as chat:
        reply = await chat.say("get me my usual, under ₹100")
        assert reply.startswith("I couldn't add your usual from Sweet Corner 85") and "₹100" in reply
        assert chat.calls("add_to_cart")[0].args["max_total"] == 100  # the limit went to the server
        assert (await cart_of(chat))["items"] == [] and await new_orders(chat) == []


async def test_a_vague_request_offers_the_usual_and_yes_takes_it(live: LiveServer) -> None:
    token = await regular(live)
    async with genie(live, [], TABLE, token=token) as chat:
        question = await chat.say("order something")
        assert question.startswith(VAGUE_QUESTION)
        assert "Or shall I get your usual: 2 × Mysore Masala Dosa (Regular) and 1 × Rava Upma" in question
        assert chat.calls("add_to_cart") == []

        summary = await chat.say("yes")  # yes to the usual: a summary, not an order
        assert summary.startswith("Your usual from Sweet Corner 85?") and "Reply **yes**" in summary
        assert await new_orders(chat) == []
        assert (await chat.say("yes")).startswith("Order placed")
        assert len(await new_orders(chat)) == 1


async def test_naming_the_restaurant_picks_that_usual_without_a_question(live: LiveServer) -> None:
    token = await regular(live, {DOSA: 1}, {PANI_PURI: 2})
    table = {"get me my usual from Urban Junction 109": Slots(intent="order", references=["my usual"])}
    async with genie(live, [], table, token=token) as chat:
        reply = await chat.say("get me my usual from Urban Junction 109")
        assert reply.startswith("Your usual from Urban Junction 109?") and "Reply **yes**" in reply
