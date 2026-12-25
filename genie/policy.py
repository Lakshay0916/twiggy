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
from genie.confirm import Reply, classify
from genie.i18n import t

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
    lang = request.get("language")
    words = _words(request.get("food_terms") or [])
    diet = effective_diet(profile, request)
    name = DIET_NAMES[diet]
    meat = sorted(words & MEAT_WORDS)
    egg = sorted(words & EGG_WORDS)
    if meat and diet != Diet.NONVEG:
        return t(lang, "conflict_meat", diet=name, food=meat[0])
    if egg and diet in {Diet.VEG, Diet.JAIN}:
        return t(lang, "conflict_egg", diet=name)
    if diet == Diet.JAIN and (root := sorted(words & JAIN_EXCLUDED)):
        return t(lang, "conflict_jain", food=root[0])
    avoid = set(profile.get("allergens") or []) | {
        a for raw in request.get("avoid_allergens") or [] for a in normalize_one(raw)
    }
    for term in request.get("food_terms") or []:
        for word in [term.lower(), *re.findall(r"[a-z]+", term.lower())]:
            hit = sorted(set(normalize_one(word)) & avoid)
            if hit:
                what = hit[0].replace("_", " ")
                return t(lang, "conflict_allergen", food=term.capitalize(), allergen=what)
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


# "show me the order summary", "go ahead", "summary dikhao": move on to a summary (F29)
PROCEED = re.compile(
    r"\b(?:summary|go ahead|proceed|place (?:it|the order|my order)|check ?out|ready to order"
    r"|aage badh(?:o|te hain)|order kar do|order karo)\b",
    re.IGNORECASE,
)
REQUEST_CONTENT = (
    "food_terms",
    "cuisine",
    "spice",
    "references",
    "max_total_rupees",
    "max_eta_min",
    "diet",
    "avoid_allergens",
)


def asks_to_proceed(text: str, request: dict[str, Any] | None, *, cart_empty: bool) -> bool:
    """The user wants the order summary now ("show me the summary", "go ahead"), the cart is
    empty, and what they said so far gives something to choose by ("jain food, gluten free").
    The message asks Genie to choose and show a summary. That summary still needs their yes."""
    said = any((request or {}).get(k) for k in REQUEST_CONTENT)
    return cart_empty and said and bool(PROCEED.search(text or ""))


CLAIMED_CART_CHANGE = re.compile(
    r"\b(?:i(?:'ve| have)? (?:added|put|replaced|updated|removed)|added .{0,80}\bto (?:your|the) cart"
    r"|(?:add|daal|dal|update|hata) kar (?:diya|diye|di)|cart mein (?:daal|dal) (?:diya|diye|di))\b",
    re.IGNORECASE,
)


def claims_cart_change(text: str) -> bool:
    """The reply says the cart was changed ("I've added two rolls", "add kar diya")."""
    return bool(CLAIMED_CART_CHANGE.search(text or ""))


def nothing_to_edit(request: dict[str, Any]) -> bool:
    """A change ("make it two", "less spicy") that names no dish or cuisine to apply it to."""
    return not (request.get("food_terms") or request.get("cuisine"))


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


def describe(request: dict[str, Any], profile: dict[str, Any] | None = None) -> str:
    """The request in words, with the diet and allergens that rule things out, so the user
    sees the real conflict ("vegetarian Chinese without soy")."""
    parts = []
    diet = effective_diet(profile or {}, request) if profile is not None or request.get("diet") else None
    if diet is not None and diet != Diet.NONVEG:
        parts.append(DIET_NAMES[diet])
    if request.get("spice") in {"spicy", "mild"}:
        parts.append(str(request["spice"]))
    what = ", ".join(request.get("food_terms") or []) or request.get("cuisine") or "food"
    parts.append(what)
    s = " ".join(parts)
    avoid = list(
        dict.fromkeys([*((profile or {}).get("allergens") or []), *(request.get("avoid_allergens") or [])])
    )
    if avoid:
        s += " without " + " or ".join(a.replace("_", " ") for a in avoid)
    if request.get("max_total_rupees"):
        s += f" under ₹{request['max_total_rupees']:g}"
    if request.get("max_eta_min"):
        s += f" arriving within {request['max_eta_min']} min"
    return s


def relax(request: dict[str, Any], drop: str, slots: dict[str, Any]) -> dict[str, Any]:
    """The request after the user accepted Genie's offer to drop ``drop``: that one limit is
    replaced by whatever this answer says about it (a new number, other food), or removed.
    Diet and allergens are never offered, so never relaxed."""
    out = dict(request)
    if drop == "eta":
        out["max_eta_min"] = slots.get("max_eta_min")
    elif drop == "price":
        out["max_total_rupees"] = slots.get("max_total_rupees")
    elif drop == "spice":
        out["spice"] = slots.get("spice")
    elif drop == "food":
        out["food_terms"] = list(slots.get("food_terms") or [])
        out["cuisine"] = slots.get("cuisine")
    return out


def relax_question(
    request: dict[str, Any],
    drop: str | None,
    found: dict[str, Any] | None,
    profile: dict[str, Any] | None = None,
) -> str:
    """The one clarifying question when nothing matches."""
    lang = request.get("language")
    head = t(lang, "relax_head", what=describe(request, profile))
    if drop is None or found is None:
        return head + t(lang, "relax_none")
    results = found.get("results") or []
    n = len(results)
    if drop == "eta":
        fastest = min((r.get("fastest_eta_min") or 999 for r in results), default=None)
        detail = t(lang, "relax_eta_detail", fastest=fastest) if fastest and fastest < 999 else ""
        return head + t(lang, "relax_eta", minutes=request["max_eta_min"], n=n, detail=detail)
    if drop == "price":
        prices = [d.get("price") for r in results for d in r.get("top_dishes") or [] if d.get("price")]
        cheapest = t(lang, "relax_price_from", price=f"₹{min(prices):g}") if prices else ""
        limit = f"₹{request['max_total_rupees']:g}"
        return head + t(lang, "relax_price", limit=limit, n=n, cheapest=cheapest)
    if drop == "spice":
        return head + t(lang, "relax_spice", n=n, spice=request["spice"])
    return head + t(lang, "relax_food", n=n)


# ------------------------------------------------------------------ usuals

USUAL_PHRASES = (
    "usual",
    "regular order",
    "my regular",
    "the regular",
    "same as always",
    "same as usual",
    "hamesha wala",
    "hamesha vala",
    "roz wala",
    "roz vala",
)
ORDINALS = {  # "1", "second", "pehla": these win over a bare "one" ("the second one")
    **{str(n + 1): n for n in range(3)},
    **dict.fromkeys(("first", "pehla", "pehli"), 0),
    **dict.fromkeys(("second", "dusra", "doosra", "dusri"), 1),
    **dict.fromkeys(("third", "teesra", "teesri"), 2),
}
NUMBER_WORDS = {"one": 0, "two": 1, "three": 2}


def wants_usual(text: str, slots: dict[str, Any]) -> bool:
    """The message asks for the user's usual order: "the usual", "my regular", "hamesha wala"."""
    said = " ".join([text, *(slots.get("references") or [])]).lower()
    if not any(p in said for p in USUAL_PHRASES):
        return False
    # "get me the usual" is an order; "what's my usual?" is a question for the tool loop
    return slots.get("intent") == "order" or len(re.findall(r"[a-z]+", text.lower())) <= 4


def _plain(name: str) -> str:
    """'Sweet Corner 85' -> 'sweet corner'; 'Rava Upma (Combo)' -> 'rava upma'."""
    return re.sub(r"\s*(\(.*?\)|\d+)\s*$", "", name).strip().lower()


def usual_named(text: str, options: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one usual whose restaurant or dish the text names ("my usual from Sweet Corner")."""
    t = text.lower()

    def names(o: dict[str, Any]) -> list[str]:
        raw = [str(o.get("restaurant_name", "")), *(str(i.get("name", "")) for i in o.get("items") or [])]
        return [n for n in map(_plain, raw) if len(n) >= 3]

    named = [o for o in options if any(n in t for n in names(o))]
    return named[0] if len(named) == 1 else None


def pick_usual(text: str, options: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The usual this reply picks out of the ones Genie offered, or None if it doesn't pick
    exactly one: a yes to a single offer, a restaurant or dish name, or a number."""
    if not options:
        return None
    if classify(text) == Reply.YES:
        return options[0] if len(options) == 1 else None
    t = text.lower()
    if named := usual_named(text, options):
        return named
    words = re.findall(r"[a-z0-9]+", t)
    for table in (ORDINALS, NUMBER_WORDS):
        picked = {table[w] for w in words if w in table}
        if picked:
            n = picked.pop()
            return options[n] if not picked and n < len(options) else None
    return None


# --------------------------------------------------------------- language

HINGLISH_MARKERS = frozenset(
    """
    haan han nahi nahin kya hai hain karo kar mangao mangwao mangwa mangwana chahiye andar wala
    wali waala waali kuch theek thik bhai yaar mujhe mera meri aur bhi dena dedo accha acha abhi
    jaldi teekha teekhi khana khaana khilao bhejo rehne chalega bilkul zyada kam wahi hamesha roz
    ke liye
    """.split()  # noqa: SIM905 - a word list reads best as text
)


def reply_language(previous: str | None, slots: dict[str, Any], text: str) -> str:
    """The conversation's language after this message. A Hinglish message (the extractor says
    so, or it has common Hindi words) switches to Hinglish; a clear English sentence (3+ words)
    switches back; a bare "yes", "ok" or "2" keeps whatever it was."""
    words = re.findall(r"[a-z]+", text.lower())
    if slots.get("language") == "hinglish" or any(w in HINGLISH_MARKERS for w in words):
        return "hinglish"
    if len(words) >= 3:
        return "en"
    return previous or "en"
