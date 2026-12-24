"""Hinglish (Phase 11): the message table, the reply language, and the yes/no allow-list."""

from __future__ import annotations

import string
from typing import Any

import pytest

from genie import policy, render
from genie.confirm import Reply, classify
from genie.i18n import MESSAGES, t
from genie.slots import Slots

PREVIEW = {
    "restaurant": {"name": "Sweet Corner 85"},
    "items": [{"qty": 2, "name": "Mysore Masala Dosa", "line_total_display": "₹544"}],
    "total": 2544,
    "total_display": "₹2,544",
    "eta_min": 21,
    "delivery_address": {"line": "12 MG Road"},
    "requires_high_value_ack": True,
    "requires_budget_ack": True,
}
ORDER = {
    "items": [{"qty": 2, "name": "Mysore Masala Dosa"}],
    "restaurant_name": "Sweet Corner 85",
    "total_display": "₹544",
    "eta_min": 21,
    "order_id": "1234567890ab",
}


def _fields(text: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(text) if f}


@pytest.mark.parametrize("key", sorted(MESSAGES))
def test_every_message_has_both_languages_with_the_same_placeholders(key: str) -> None:
    texts = MESSAGES[key]
    assert set(texts) == {"en", "hinglish"}
    assert _fields(texts["en"]) == _fields(texts["hinglish"]), key


def test_unknown_language_falls_back_to_english() -> None:
    assert t("fr", "okay") == "Okay." and t(None, "okay") == "Okay." and t("hinglish", "okay") == "Theek hai."


def test_the_summary_and_receipt_in_hinglish_keep_the_numbers_from_the_data() -> None:
    msg = render.preview_message(PREVIEW, {"default_budget": 500}, "hinglish")
    assert msg.startswith("Sweet Corner 85 se aapka order:")
    assert "• 2 × Mysore Masala Dosa: ₹544" in msg
    assert "Total ₹2,544 · lagbhag 21 min mein · 12 MG Road par" in msg
    assert "₹2,000 se upar hai (₹2,544). Pakka?" in msg and "₹500 se ₹2,044 zyada hai" in msg
    assert msg.endswith("place karne se pehle ek baar aur confirm karwaunga.")
    again = render.second_ask_message(PREVIEW, {"default_budget": 500}, "hinglish")
    assert again.startswith("Ek baar pakka kar lein:") and "Pakka?" not in again and "**haan**" in again
    placed = render.placed_message(ORDER, "hinglish")
    assert placed.startswith("Order ho gaya ✅ 2 × Mysore Masala Dosa, Sweet Corner 85 se, ₹544.")
    assert "(order 12345678;" in placed
    # English is unchanged
    assert render.placed_message(ORDER).startswith(
        "Order placed ✅ 2 × Mysore Masala Dosa from Sweet Corner 85"
    )


def test_a_copied_hinglish_summary_is_cut_from_the_models_text() -> None:
    lead = "Yeh lo, teekha paneer!\nSweet Corner 85 se aapka order:\n• 1 × Paneer"
    assert render.strip_echo(lead) == "Yeh lo, teekha paneer!"


def test_policy_questions_follow_the_request_language() -> None:
    q = policy.find_conflict({"diet": "veg"}, {"food_terms": ["chicken biryani"], "language": "hinglish"})
    assert q is not None and q.startswith("Aap vegetarian ho, isliye chicken order nahi kar sakta.")
    q = policy.relax_question({"cuisine": "Chinese", "language": "hinglish"}, None, None, {"diet": "veg"})
    assert q == "Abhi aapke paas vegetarian Chinese nahi mila. Kya badalna chahoge: dish, budget ya time?"


@pytest.mark.parametrize(
    ("previous", "language", "text", "expected"),
    [
        (None, "en", "kuch spicy mangao 300 ke andar, peanuts nahi", "hinglish"),  # Hindi words
        (None, "hinglish", "paneer tikka please", "hinglish"),  # the extractor says so
        ("hinglish", "en", "haan", "hinglish"),
        ("hinglish", "en", "yes", "hinglish"),  # a bare yes keeps the language
        ("hinglish", "en", "2", "hinglish"),
        ("hinglish", "en", "I want something mild instead", "en"),  # a clear English sentence
        ("en", "en", "ok", "en"),
        (None, "en", "order something spicy under 300", "en"),
    ],
)
def test_reply_language_is_sticky(previous: str | None, language: str, text: str, expected: str) -> None:
    assert policy.reply_language(previous, {"language": language}, text) == expected


@pytest.mark.parametrize(
    "text", ["haan", "Haan bhai!", "theek hai, kar do", "bilkul", "haan mangwa do", "pakka", "Ji kar do 👍"]
)
def test_hinglish_yes(text: str) -> None:
    assert classify(text) == Reply.YES


@pytest.mark.parametrize("text", ["nahi", "nahi yaar", "abhi nahi", "mat karo", "ruko", "chhodo"])
def test_hinglish_no(text: str) -> None:
    assert classify(text) == Reply.NO


@pytest.mark.parametrize(
    "text", ["haan par do kar do", "shayad", "haan ya nahi pata nahi", "kar do na thoda kam"]
)
def test_unclear_hinglish_is_not_a_yes(text: str) -> None:
    assert classify(text) == Reply.UNCLEAR


def test_food_terms_come_out_as_catalogue_english() -> None:
    from genie.slots import Slots, normalize_food_terms

    # hi-eggetarian (F17): one literal term "anda curry" matched no dish in the catalogue
    assert normalize_food_terms(["anda curry ya egg wala kuch"]) == ["egg curry", "egg"]
    assert normalize_food_terms(["Murgh biryani", "machli fry"]) == ["chicken biryani", "fish fry"]
    assert normalize_food_terms(["aloo paratha", "paneer, dal"]) == ["aloo paratha", "paneer", "dal"]
    assert normalize_food_terms(["egg", "anda", "kuch bhi"]) == ["egg"]
    assert Slots(intent="order", food_terms=["anda bhurji"]).food_terms == ["egg bhurji"]


def test_claimed_cart_changes_are_recognised() -> None:
    from genie.policy import claims_cart_change, nothing_to_edit

    for text in [
        "I've added two Chicken Kathi Rolls from Biryani Express 93 instead.",
        "I added the Gulab Jamun (Large) to your cart.",
        "Added 2 × Paneer Tikka to your cart.",
        "Paneer Butter Masala cart mein add kar diya hai.",
    ]:
        assert claims_cart_change(text), text
    for text in ["Shall I add the Gulab Jamun?", "Want me to put it in your cart?", "Kya add karun?", ""]:
        assert not claims_cart_change(text), text
    assert nothing_to_edit({"quantity": 2, "references": ["it"]})
    assert not nothing_to_edit({"food_terms": ["coke"]})


def test_the_suggestion_line_follows_the_weather_and_the_reply_language() -> None:
    from genie.render import suggestion_line

    base: dict[str, Any] = {
        "city": "Bengaluru",
        "meal": "snacks",
        "suggestions": [{"restaurant_name": "Dosa Junction 7", "dish": {"name": "Medu Vada"}}],
    }
    rain = {**base, "weather": {"condition": "rain", "temperature_c": 22.0}}
    assert suggestion_line(rain) == "Raining in Bengaluru, fancy some hot Medu Vada from Dosa Junction 7?"
    assert suggestion_line(rain, "hinglish") == (
        "Bengaluru mein baarish ho rahi hai, garma-garam Medu Vada (Dosa Junction 7) kaisa rahega?"
    )
    assert suggestion_line({**base, "weather": None}) == (
        "Snack time in Bengaluru: how about Medu Vada from Dosa Junction 7?"
    )
    assert suggestion_line({**base, "weather": None, "meal": "breakfast"}, "hinglish") == (
        "Bengaluru mein Nashte ka time hai: Medu Vada (Dosa Junction 7) kaisa rahega?"
    )
    assert suggestion_line({**base, "suggestions": []}) is None


def test_a_missing_intent_is_read_from_what_the_message_says() -> None:
    # F23: the Groq fallback returned {"diet": "jain", "avoid_allergens": ["gluten"]} with no intent
    assert Slots.model_validate({"diet": "jain", "avoid_allergens": ["gluten"]}).intent == "order"
    assert Slots.model_validate({"food_terms": ["dosa"], "intent": None}).intent == "order"
    assert Slots.model_validate({"intent": "question", "avoid_allergens": ["peanut"]}).intent == "question"
    assert Slots.model_validate({}).intent == "question"  # nothing said: unchanged
    assert Slots.model_validate({"is_confirmation": "yes", "diet": "veg"}).intent == "question"
    assert Slots().intent == "question"
