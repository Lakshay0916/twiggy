"""Diet matrix (see docs/DATA_NOTES.md §3).

Dishes carry the dataset's ``veg_type`` (veg | egg | nonveg) plus ``contains_egg``
(veg_type == egg OR "egg" in allergens) and ``jain_friendly``.

| diet        | allowed dishes                                   |
|-------------|--------------------------------------------------|
| nonveg      | everything                                       |
| eggetarian  | veg_type in (veg, egg)                           |
| veg         | veg_type == veg and not contains_egg             |
| jain        | veg_type == veg and jain_friendly and no egg     |
"""

from __future__ import annotations

from enum import StrEnum


class Diet(StrEnum):
    NONVEG = "nonveg"
    EGGETARIAN = "eggetarian"
    VEG = "veg"
    JAIN = "jain"


# Higher = stricter. A request diet may only move a user *up* this ladder.
STRICTNESS: dict[Diet, int] = {Diet.NONVEG: 0, Diet.EGGETARIAN: 1, Diet.VEG: 2, Diet.JAIN: 3}

VEG_TYPES = frozenset({"veg", "egg", "nonveg"})

_ALIASES: dict[str, Diet] = {
    "nonveg": Diet.NONVEG,
    "non_veg": Diet.NONVEG,
    "non-veg": Diet.NONVEG,
    "non veg": Diet.NONVEG,
    "non vegetarian": Diet.NONVEG,
    "non-vegetarian": Diet.NONVEG,
    "nonvegetarian": Diet.NONVEG,
    "eggetarian": Diet.EGGETARIAN,
    "eggitarian": Diet.EGGETARIAN,
    "ovo-vegetarian": Diet.EGGETARIAN,
    "veg": Diet.VEG,
    "vegetarian": Diet.VEG,
    "jain": Diet.JAIN,
}


def parse_diet(value: str) -> Diet:
    """Parse a user-supplied diet string. Raises ValueError for unknown values."""
    key = " ".join(value.strip().lower().split())
    try:
        return _ALIASES[key]
    except KeyError:
        raise ValueError(f"unknown diet {value!r}; expected one of: veg, jain, eggetarian, nonveg") from None


def stricter(a: Diet, b: Diet) -> Diet:
    """The stricter of two diets (merging a request diet into a profile never loosens it)."""
    return a if STRICTNESS[a] >= STRICTNESS[b] else b


def dish_allowed(diet: Diet, *, veg_type: str, contains_egg: bool, jain_friendly: bool) -> bool:
    if veg_type not in VEG_TYPES:  # unknown classification: only an unrestricted diet may have it
        return diet is Diet.NONVEG
    if diet is Diet.NONVEG:
        return True
    if diet is Diet.EGGETARIAN:
        return veg_type in ("veg", "egg")
    if diet is Diet.VEG:
        return veg_type == "veg" and not contains_egg
    return veg_type == "veg" and jain_friendly and not contains_egg
