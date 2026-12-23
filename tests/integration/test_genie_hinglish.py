"""A Hinglish conversation through Genie's graph (live server, scripted model and slots)."""

from __future__ import annotations

from typing import Any

from genie.slots import Slots
from tests.conftest import LiveServer
from tests.fakes import call, say
from tests.integration.test_genie_graph import add_cheapest, genie

ASK = "kuch spicy mangao 300 ke andar, peanuts nahi"
TABLE = {
    ASK: Slots(
        intent="order", spice="spicy", max_total_rupees=300, avoid_allergens=["peanut"], language="hinglish"
    ),
    "haan kar do": Slots(intent="question", is_confirmation="yes", language="hinglish"),
    "kuch mangao": Slots(intent="order", language="hinglish"),
    "Something mild please, under 200": Slots(intent="order", spice="mild", max_total_rupees=200),
}


async def test_a_hinglish_order_gets_a_hinglish_summary_and_haan_places_it(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [
        call("search_restaurants", spice_min=4, only_matching=True),
        add_cheapest(picked),
        say("Yeh lo!"),
    ]
    async with genie(live, steps, TABLE, diet="veg") as chat:
        summary = await chat.say(ASK)
        assert "se aapka order:" in summary and "Order place karne ke liye **haan** bolo" in summary
        add = chat.calls("add_to_cart")[0]
        assert add.args["max_total"] == 300 and add.args["avoid_allergens"] == ["peanut"]  # limits in code
        assert (await chat.state())["language"] == "hinglish"
        assert "Hinglish" in str(chat.fake.seen[0][0].content)  # the model is told to reply in Hinglish

        placed = await chat.say("haan kar do")
        assert placed.startswith("Order ho gaya ✅") and "pahunch jayega" in placed
        assert len(await chat.orders()) == 1


async def test_a_vague_hinglish_request_gets_one_hinglish_question(live: LiveServer) -> None:
    async with genie(live, [], TABLE, diet="veg") as chat:
        reply = await chat.say("kuch mangao")
        assert reply.startswith("Zaroor! Kya khaane ka mann hai?")
        assert chat.calls("add_to_cart") == []


async def test_switching_back_to_english_switches_the_replies(live: LiveServer) -> None:
    picked: dict[str, Any] = {}
    steps = [call("search_restaurants", spice_max=1, only_matching=True), add_cheapest(picked), say("Here.")]
    async with genie(live, steps, TABLE, diet="veg") as chat:
        assert (await chat.say("kuch mangao")).startswith("Zaroor!")
        summary = await chat.say("Something mild please, under 200")
        assert "Here's your order from" in summary and "Reply **yes**" in summary


# F18: sample-11/25/32/39 ("make it two" on an empty cart) and sample-15 (claimed an add it never made)
EDITS = {
    "make it two": Slots(intent="edit", quantity=2, references=["it"]),
    "paneer for two": Slots(intent="order", food_terms=["paneer"], quantity=2),
}


async def test_make_it_two_on_an_empty_cart_asks_without_the_model(live: LiveServer) -> None:
    async with genie(live, [], EDITS, diet="nonveg") as chat:
        reply = await chat.say("make it two")
        assert reply.startswith("Your cart is empty, so there's nothing to change yet.")
        assert chat.fake.seen == [] and chat.calls("add_to_cart") == []


async def test_a_claimed_add_that_never_happened_is_not_passed_on(live: LiveServer) -> None:
    steps = [
        call("search_restaurants", query="paneer"),
        say("I've added two Paneer Tikka Rolls from Biryani Express 93."),
        say("I added them to your cart."),  # claims it again after Twiggy's note
    ]
    async with genie(live, steps, EDITS, diet="nonveg") as chat:
        reply = await chat.say("paneer for two")
        assert reply.startswith("I couldn't add that to your cart, so nothing has changed."), reply
        assert "not the user" in str(chat.fake.seen[-1][-1].content)  # the model was told once
        assert chat.calls("add_to_cart") == []
