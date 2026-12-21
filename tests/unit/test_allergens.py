import pytest

from core.domain.allergens import CANONICAL, conflicts, normalize_allergens, normalize_one, unknown_allergens


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("peanut", ["peanut"]),
        ("Peanuts", ["peanut"]),
        ("groundnut", ["peanut"]),
        ("moongphali", ["peanut"]),
        ("peanut-free", ["peanut"]),
        ("peanut allergy", ["peanut"]),
        ("tree nut", ["tree_nut"]),
        ("Tree-Nuts", ["tree_nut"]),
        ("cashew", ["tree_nut"]),
        ("kaju", ["tree_nut"]),
        ("nuts", ["peanut", "tree_nut"]),
        ("milk", ["dairy"]),
        ("lactose", ["dairy"]),
        ("paneer", ["dairy"]),
        ("wheat", ["gluten"]),
        ("gluten free", ["gluten"]),
        ("maida", ["gluten"]),
        ("eggs", ["egg"]),
        ("anda", ["egg"]),
        ("soya", ["soy"]),
        ("tofu", ["soy"]),
        ("prawns", ["shellfish"]),
        ("shrimp", ["shellfish"]),
        ("crab", ["shellfish"]),
    ],
)
def test_synonyms(raw: str, expected: list[str]) -> None:
    assert normalize_allergens([raw]) == expected


def test_canonical_tokens_are_stable() -> None:
    for token in CANONICAL:
        assert normalize_one(token) == (token,)


def test_dedup_and_sort() -> None:
    assert normalize_allergens(["Milk", "dairy", "groundnut", "PEANUT", " "]) == ["dairy", "peanut"]


def test_unknown_is_kept_not_dropped() -> None:
    assert normalize_allergens(["Sesame Seeds"]) == ["sesame_seeds"]
    assert unknown_allergens(["sesame", "peanut"]) == ["sesame"]


def test_conflicts() -> None:
    assert conflicts(["gluten", "dairy"], ["dairy", "peanut"]) == ["dairy"]
    assert conflicts([], ["peanut"]) == []
