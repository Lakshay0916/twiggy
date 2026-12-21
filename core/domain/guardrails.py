"""Per-dish safety rules: the single place that decides whether a dish is safe for a user.

Search counts, menus and (from Phase 3) the cart and checkout all call
``dish_violations``. Request-level constraints can only *add* restrictions: a request
diet looser than the profile is ignored, and extra allergens are unioned in.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from core.domain.allergens import normalize_allergens
from core.domain.diet import Diet, dish_allowed, stricter
from core.domain.errors import ErrorCode


class DishFacts(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def veg_type(self) -> str: ...
    @property
    def contains_egg(self) -> bool: ...
    @property
    def jain_friendly(self) -> bool: ...
    @property
    def allergens(self) -> Sequence[str]: ...


@dataclass(frozen=True)
class Rules:
    """The effective diet and allergen rules for one request."""

    diet: Diet
    avoid: frozenset[str]

    @classmethod
    def merge(
        cls,
        *,
        profile_diet: Diet,
        profile_allergens: Iterable[str],
        request_diet: Diet | None = None,
        extra_avoid: Iterable[str] = (),
    ) -> Rules:
        diet = stricter(profile_diet, request_diet) if request_diet else profile_diet
        avoid = frozenset(normalize_allergens([*profile_allergens, *extra_avoid]))
        return cls(diet=diet, avoid=avoid)


@dataclass(frozen=True)
class Violation:
    code: ErrorCode
    detail: str


def effective_allergens(dish: DishFacts) -> frozenset[str]:
    """A dish's allergens, with egg added whenever the dish contains egg."""
    tags = set(dish.allergens)
    if dish.contains_egg:
        tags.add("egg")
    return frozenset(tags)


def dish_violations(rules: Rules, dish: DishFacts) -> list[Violation]:
    """Every reason ``dish`` is unsafe under ``rules`` (empty list = safe). Diet first."""
    out: list[Violation] = []
    if not dish_allowed(
        rules.diet, veg_type=dish.veg_type, contains_egg=dish.contains_egg, jain_friendly=dish.jain_friendly
    ):
        out.append(
            Violation(ErrorCode.DIET_CONFLICT, f"{dish.name} isn't allowed on a {rules.diet.value} diet")
        )
    hit = sorted(effective_allergens(dish) & rules.avoid)
    if hit:
        out.append(Violation(ErrorCode.ALLERGEN_CONFLICT, f"{dish.name} contains {', '.join(hit)}"))
    return out


def is_safe(rules: Rules, dish: DishFacts) -> bool:
    return not dish_violations(rules, dish)
