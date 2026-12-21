"""Allergen vocabulary and normalisation (see docs/DATA_NOTES.md §11).

The dataset already uses the 7 canonical tokens. User input (profiles, eval tokens,
tool args) is normalised through the synonym map. A word may expand to *several*
canonical allergens ("nuts" -> peanut + tree_nut): when in doubt, block more.

Unknown allergens are kept (snake_cased) rather than dropped: silently discarding
something a user is allergic to would be unsafe. No dataset dish carries an unknown
tag, so it simply never matches; callers can surface ``unknown_allergens`` as a warning.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

CANONICAL: frozenset[str] = frozenset({"peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish"})

_SYNONYMS: dict[str, tuple[str, ...]] = {
    # peanut
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "moongphali": ("peanut",),
    "mungfali": ("peanut",),
    "arachis": ("peanut",),
    "peanut_butter": ("peanut",),
    # tree nuts
    "tree_nut": ("tree_nut",),
    "tree_nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "almond": ("tree_nut",),
    "almonds": ("tree_nut",),
    "badam": ("tree_nut",),
    "cashew": ("tree_nut",),
    "cashews": ("tree_nut",),
    "kaju": ("tree_nut",),
    "walnut": ("tree_nut",),
    "walnuts": ("tree_nut",),
    "akhrot": ("tree_nut",),
    "pistachio": ("tree_nut",),
    "pistachios": ("tree_nut",),
    "pista": ("tree_nut",),
    "hazelnut": ("tree_nut",),
    "hazelnuts": ("tree_nut",),
    "pecan": ("tree_nut",),
    "pecans": ("tree_nut",),
    "macadamia": ("tree_nut",),
    # ambiguous "nuts": block both
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    # dairy
    "dairy": ("dairy",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "cheese": ("dairy",),
    "paneer": ("dairy",),
    "butter": ("dairy",),
    "ghee": ("dairy",),
    "cream": ("dairy",),
    "curd": ("dairy",),
    "dahi": ("dairy",),
    "yogurt": ("dairy",),
    "yoghurt": ("dairy",),
    "doodh": ("dairy",),
    # gluten
    "gluten": ("gluten",),
    "wheat": ("gluten",),
    "maida": ("gluten",),
    "atta": ("gluten",),
    "barley": ("gluten",),
    "rye": ("gluten",),
    "semolina": ("gluten",),
    "rava": ("gluten",),
    "sooji": ("gluten",),
    "suji": ("gluten",),
    # egg
    "egg": ("egg",),
    "eggs": ("egg",),
    "anda": ("egg",),
    # soy
    "soy": ("soy",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "soy_sauce": ("soy",),
    "tofu": ("soy",),
    # shellfish
    "shellfish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "shrimps": ("shellfish",),
    "crab": ("shellfish",),
    "lobster": ("shellfish",),
    "jhinga": ("shellfish",),
    "crustacean": ("shellfish",),
    "crustaceans": ("shellfish",),
}

_STRIP_SUFFIXES = ("_allergy", "_allergic", "_free", "_intolerance")


def _key(raw: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
    for suffix in _STRIP_SUFFIXES:
        if key.endswith(suffix):
            key = key[: -len(suffix)]
    return key


def normalize_one(raw: str) -> tuple[str, ...]:
    """Map one user-supplied allergen word to canonical token(s). Empty input -> ()."""
    key = _key(raw)
    if not key:
        return ()
    return _SYNONYMS.get(key, (key,))


def normalize_allergens(values: Iterable[str]) -> list[str]:
    """Normalise, de-duplicate and sort a list of user-supplied allergens."""
    out: set[str] = set()
    for v in values:
        out.update(normalize_one(v))
    return sorted(out)


def unknown_allergens(values: Iterable[str]) -> list[str]:
    """Canonicalised allergens that are not in the dataset vocabulary."""
    return sorted(a for a in normalize_allergens(values) if a not in CANONICAL)


def conflicts(dish_allergens: Iterable[str], avoid: Iterable[str]) -> list[str]:
    """Allergens of a dish that the user must avoid."""
    avoid_set = set(avoid)
    return sorted({a for a in dish_allergens if a in avoid_set})
