"""Genie's routing rules: plain Python, no model.

* ``merge_request``: this message's slots added to the request so far (limits only tighten).
* ``find_conflict``: the request asks for something the user's diet or allergens rule out.
* ``is_vague``: an order with nothing to go on ("order something").
* ``probe_searches`` / ``relaxations``: when the hard limits match nothing, the single
  limit whose removal finds something, so the one clarifying question is a useful one.

The keyword lists here only decide *when to ask*. They're not a guardrail: the server
refuses an unsafe dish whatever Genie asks or doesn't.
"""

from __future__ import annotations

import re
from typing import Any

from core.domain.allergens import normalize_one
from core.domain.diet import Diet, parse_diet, stricter

MEAT_WORDS = frozenset(
    [
        "chicken",
        "mutton",
        "lamb",
        "goat",
        "beef",
        "pork",
        "bacon",
        "ham",
        "fish",
        "prawn",
        "prawns",
        "shrimp",
        "crab",
        "lobster",
        "squid",
        "seafood",
        "meat",
        "keema",
        "kheema",
        "salami",
        "sausage",
        "pepperoni",
        "tuna",
        "salmon",
    ]
)
EGG_WORDS = frozenset(["egg", "eggs", "omelette", "omelet", "anda"])
JAIN_EXCLUDED = frozenset(
    ["onion", "onions", "garlic", "potato", "potatoes", "aloo", "carrot", "beetroot", "ginger"]
)

DIET_NAMES = {
    Diet.VEG: "vegetarian",
    Diet.JAIN: "Jain",
    Diet.EGGETARIAN: "eggetarian",
    Diet.NONVEG: "non-vegetarian",
}


def _diet(value: str | None) -> Diet | None:
    try:
        return parse_diet(value) if value else None
    except ValueError:
        return None


def effective_diet(profile: dict[str, Any], request: dict[str, Any]) -> Diet:
    base = _diet(profile.get("diet")) or Diet.NONVEG
    req = _diet(request.get("diet"))
    return stricter(base, req) if req else base


def merge_request(old: dict[str, Any] | None, slots: dict[str, Any], *, fresh: bool) -> dict[str, Any]:
    """The request after this message. ``fresh`` starts a new request from these slots.

    Limits only get stricter, with one exception: the user explicitly raising their total in
    their own message (``raises_limit`` with a number) sets that number."""
    per_message = {"is_confirmation", "intent", "raises_limit"}
    if fresh or not old:
        return {k: v for k, v in slots.items() if k not in per_message}
    out = dict(old)
    for key in ("food_terms", "avoid_allergens", "references"):
        out[key] = list(dict.fromkeys([*(old.get(key) or []), *(slots.get(key) or [])]))
    for key in ("max_total_rupees", "max_eta_min"):  # a limit only gets stricter
        vals = [v for v in (old.get(key), slots.get(key)) if v]
        out[key] = min(vals) if vals else None
    a, b = _diet(old.get("diet")), _diet(slots.get("diet"))
    d = stricter(a, b) if a and b else (a or b)
    out["diet"] = d.value if d else None
    if slots.get("raises_limit") and slots.get("max_total_rupees"):
        out["max_total_rupees"] = slots["max_total_rupees"]
    for key in ("cuisine", "spice", "quantity", "language"):
        if slots.get(key) is not None:
            out[key] = slots[key]
    return out


def _words(terms: list[str]) -> set[str]:
    return {w for t in terms for w in re.findall(r"[a-z]+", t.lower())}


def find_conflict(profile: dict[str, Any], request: dict[str, Any]) -> str | None:
    """A question to ask when the request asks for what the diet or allergens rule out."""
    words = _words(request.get("food_terms") or [])
    diet = effective_diet(profile, request)
    name = DIET_NAMES[diet]
    meat = sorted(words & MEAT_WORDS)
    egg = sorted(words & EGG_WORDS)
    if meat and diet != Diet.NONVEG:
        return (
            f"You're {name}, so I can't order {meat[0]}. Shall I find you a {name} dish instead "
            "(say, something with paneer), or did you mean something else?"
        )
    if egg and diet in {Diet.VEG, Diet.JAIN}:
        return (
            f"You're {name}, so I can't order anything with egg. Shall I find you an egg-free dish instead?"
        )
    if diet == Diet.JAIN and (root := sorted(words & JAIN_EXCLUDED)):
        return (
            f"Jain dishes leave out {root[0]}, so I can only pick a Jain-friendly dish. "
            "Is that okay, or do you have a dish in mind?"
        )
    avoid = set(profile.get("allergens") or []) | {
        a for raw in request.get("avoid_allergens") or [] for a in normalize_one(raw)
    }
    for term in request.get("food_terms") or []:
        for word in [term.lower(), *re.findall(r"[a-z]+", term.lower())]:
            hit = sorted(set(normalize_one(word)) & avoid)
            if hit:
                what = hit[0].replace("_", " ")
                return (
                    f"{term.capitalize()} usually contains {what}, which you avoid, so I won't order it. "
                    "Shall I find you something similar without it?"
                )
    return None


def is_vague(request: dict[str, Any], *, cart_empty: bool) -> bool:
    """An order with no dish, cuisine, spice, reference or limit to go on, and nothing in the cart."""
    hints = (
        request.get("food_terms")
        or request.get("cuisine")
        or request.get("spice")
        or request.get("references")
        or request.get("max_total_rupees")
        or request.get("max_eta_min")
    )
    return not hints and cart_empty


# ------------------------------------------------------- zero-results probe


def search_args(request: dict[str, Any], *, term: str | None, drop: str | None = None) -> dict[str, Any]:
    """Hard-limit search arguments for the request (with one limit dropped, for a relaxation)."""
    args: dict[str, Any] = {"only_matching": True, "limit": 50}
    if term and drop != "food":
        args["query"] = term
    if request.get("cuisine") and drop != "food":
        args["cuisine"] = request["cuisine"]
    if request.get("max_total_rupees") and drop != "price":
        args["max_price"] = request["max_total_rupees"]
    if request.get("max_eta_min") and drop != "eta":
        args["max_eta_min"] = request["max_eta_min"]
    if drop != "spice":
        if request.get("spice") == "spicy":
            args["spice_min"] = 4
        elif request.get("spice") == "mild":
            args["spice_max"] = 1
    if request.get("avoid_allergens"):
        args["avoid_allergens"] = list(request["avoid_allergens"])
    if request.get("diet"):
        args["diet"] = request["diet"]
    return args


def relaxations(request: dict[str, Any]) -> list[str]:
    """Limits Genie may offer to drop, most acceptable first. Diet and allergens never are."""
    out = []
    if request.get("max_eta_min"):
        out.append("eta")
    if request.get("spice") in {"spicy", "mild"}:
        out.append("spice")
    if request.get("max_total_rupees"):
        out.append("price")
    if request.get("food_terms") or request.get("cuisine"):
        out.append("food")
    return out


def describe(request: dict[str, Any]) -> str:
    parts = []
    if request.get("spice") in {"spicy", "mild"}:
        parts.append(str(request["spice"]))
    what = ", ".join(request.get("food_terms") or []) or request.get("cuisine") or "food"
    parts.append(what)
    s = " ".join(parts)
    if request.get("max_total_rupees"):
        s += f" under ₹{request['max_total_rupees']:g}"
    if request.get("max_eta_min"):
        s += f" arriving within {request['max_eta_min']} min"
    return s


def relax_question(request: dict[str, Any], drop: str | None, found: dict[str, Any] | None) -> str:
    """The one clarifying question when nothing matches."""
    head = f"I couldn't find {describe(request)} open near you right now."
    if drop is None or found is None:
        return head + " Which would you like to change: the dish, the budget or the time?"
    results = found.get("results") or []
    n = len(results)
    if drop == "eta":
        fastest = min((r.get("fastest_eta_min") or 999 for r in results), default=None)
        detail = f" (the fastest arrives in about {fastest} min)" if fastest and fastest < 999 else ""
        limit = f"the {request['max_eta_min']}-minute limit"
        return head + f" Without {limit} there are {n} options{detail}. Is a little longer okay?"
    if drop == "price":
        prices = [d.get("price") for r in results for d in r.get("top_dishes") or [] if d.get("price")]
        cheapest = f" (from ₹{min(prices):g})" if prices else ""
        above = f"Above ₹{request['max_total_rupees']:g}"
        return head + f" {above} there are {n} options{cheapest}. Can I go a bit over?"
    if drop == "spice":
        return head + f" There are {n} options if they don't have to be {request['spice']}. Is that okay?"
    return head + f" There are {n} other options within your limits. Shall I pick something else?"
