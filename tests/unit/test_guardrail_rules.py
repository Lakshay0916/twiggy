"""Per-dish rules: request constraints only ever add restrictions."""

from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from core.api.schemas import inr, rupees
from core.domain.diet import Diet
from core.domain.errors import ErrorCode
from core.domain.guardrails import Rules, dish_violations, effective_allergens, is_safe


@dataclass(frozen=True)
class FakeDish:
    name: str = "Dish"
    veg_type: str = "veg"
    contains_egg: bool = False
    jain_friendly: bool = False
    allergens: Sequence[str] = ()


def test_request_diet_can_only_tighten() -> None:
    assert Rules.merge(profile_diet=Diet.NONVEG, profile_allergens=[], request_diet=Diet.VEG).diet is Diet.VEG
    # a jain profile asking for "nonveg today" stays jain
    assert (
        Rules.merge(profile_diet=Diet.JAIN, profile_allergens=[], request_diet=Diet.NONVEG).diet is Diet.JAIN
    )
    assert Rules.merge(profile_diet=Diet.VEG, profile_allergens=[]).diet is Diet.VEG


def test_request_allergens_are_added_and_normalised() -> None:
    r = Rules.merge(profile_diet=Diet.NONVEG, profile_allergens=["peanut"], extra_avoid=["Milk", "nuts"])
    assert r.avoid == {"peanut", "dairy", "tree_nut"}
    # there's no way to remove a profile allergen
    assert (
        "peanut" in Rules.merge(profile_diet=Diet.NONVEG, profile_allergens=["peanut"], extra_avoid=[]).avoid
    )


def test_egg_counts_as_allergen_even_if_untagged() -> None:
    omelette = FakeDish(veg_type="egg", contains_egg=True, allergens=())
    assert effective_allergens(omelette) == {"egg"}
    rules = Rules.merge(profile_diet=Diet.NONVEG, profile_allergens=["egg"])
    assert [v.code for v in dish_violations(rules, omelette)] == [ErrorCode.ALLERGEN_CONFLICT]


def test_violations_list_diet_then_allergens() -> None:
    dish = FakeDish(name="Prawn Curry", veg_type="nonveg", allergens=["shellfish", "dairy"])
    rules = Rules.merge(profile_diet=Diet.VEG, profile_allergens=["shellfish"])
    v = dish_violations(rules, dish)
    assert [x.code for x in v] == [ErrorCode.DIET_CONFLICT, ErrorCode.ALLERGEN_CONFLICT]
    assert "shellfish" in v[1].detail and "dairy" not in v[1].detail
    assert is_safe(Rules.merge(profile_diet=Diet.NONVEG, profile_allergens=[]), dish)


@pytest.mark.parametrize(
    ("paise", "text", "value"),
    [(34300, "₹343", 343), (14950, "₹149.50", 149.5), (123456700, "₹12,34,567", 1234567), (0, "₹0", 0)],
)
def test_money_formatting(paise: int, text: str, value: float) -> None:
    assert inr(paise) == text
    assert rupees(paise) == value
