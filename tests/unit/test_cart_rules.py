"""Pricing, session constraints and GuardrailService.check_cart, with no database."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from core.domain.diet import Diet
from core.domain.errors import DomainError, ErrorCode
from core.domain.eta import DeliveryParams
from core.domain.geo import Point
from core.domain.guardrails import BudgetStatus, GuardrailService, Placement, Rules, SessionConstraints
from core.domain.pricing import PricingParams, high_value, inr, price

NOON = datetime(2026, 12, 21, 6, 30, tzinfo=UTC)  # 12:00 IST
LATE = datetime(2026, 12, 21, 18, 0, tzinfo=UTC)  # 23:30 IST

# ---------------------------------------------------------------------- pricing


def test_gst_is_included_not_added() -> None:
    t = price([(27200, 1)], PricingParams())
    assert t.subtotal_paise == t.total_paise == 27200
    assert t.gst_included_paise == round(27200 * 5 / 105) == 1295
    assert t.delivery_fee_paise == 0


def test_delivery_fee_only_on_non_empty_carts() -> None:
    p = PricingParams(delivery_fee_paise=2500)
    assert price([(10000, 2)], p).total_paise == 22500
    assert price([], p).total_paise == 0


@pytest.mark.parametrize(("total", "needs"), [(199_999, False), (200_000, False), (200_001, True)])
def test_high_value_boundary(total: int, needs: bool) -> None:
    assert high_value(total, PricingParams()) is needs


def test_pricing_validation() -> None:
    with pytest.raises(ValueError):
        PricingParams(gst_percent=-1)
    with pytest.raises(ValueError):
        PricingParams(delivery_fee_paise=-1)
    with pytest.raises(ValueError):
        PricingParams(high_value_threshold_paise=0)
    with pytest.raises(ValueError):
        price([(-1, 1)], PricingParams())
    assert inr(200_000) == "₹2,000" and inr(200_001) == "₹2,000.01" and inr(-500) == "-₹5"


# ---------------------------------------------------------- session constraints


def test_constraints_only_tighten() -> None:
    a = SessionConstraints.build(diet=Diet.VEG, avoid=["peanut"], max_total_paise=30000, max_eta_min=30)
    b = SessionConstraints.build(diet=Diet.NONVEG, avoid=["milk"], max_total_paise=100000, max_eta_min=60)
    merged = a.tighten(b)
    assert merged.diet is Diet.VEG  # a looser diet is ignored
    assert merged.avoid == {"peanut", "dairy"}  # allergens only accumulate
    assert merged.max_total_paise == 30000 and merged.max_eta_min == 30  # limits only go down
    assert b.tighten(a) == merged  # order doesn't matter
    assert SessionConstraints().tighten(b) == b and b.tighten(SessionConstraints()) == b
    assert a.tighten(SessionConstraints.build(diet=Diet.JAIN)).diet is Diet.JAIN


def test_constraints_round_trip_and_validation() -> None:
    c = SessionConstraints.build(diet=Diet.JAIN, avoid=["Groundnut"], max_total_paise=15000, max_eta_min=40)
    assert SessionConstraints.from_json(c.to_json()) == c
    assert SessionConstraints.from_json(None) == SessionConstraints() == SessionConstraints.from_json({})
    for bad in ({"max_total_paise": 0}, {"max_eta_min": -5}):
        with pytest.raises(DomainError) as e:
            SessionConstraints.build(**bad)  # type: ignore[arg-type]
        assert e.value.code is ErrorCode.VALIDATION_ERROR


def test_constraints_never_loosen_profile_rules() -> None:
    c = SessionConstraints.build(diet=Diet.NONVEG)
    rules = c.rules(profile_diet=Diet.JAIN, profile_allergens=["peanut"])
    assert rules == Rules(Diet.JAIN, frozenset({"peanut"}))


# ------------------------------------------------------------- check_cart


@dataclass(frozen=True)
class FakeRestaurant:
    id: str = "R1"
    name: str = "Test Kitchen"
    city: str = "Bengaluru"
    lat: float = 12.97
    lng: float = 77.59
    is_open: bool = True
    open_hours: Sequence[dict[str, Any]] = field(
        default_factory=lambda: [{"open": "10:00", "close": "23:00"}]
    )


@dataclass(frozen=True)
class FakeDish:
    id: str = "D1"
    name: str = "Dal"
    veg_type: str = "veg"
    contains_egg: bool = False
    jain_friendly: bool = True
    allergens: Sequence[str] = ()
    prep_time_min: int = 15


HOME = Placement("Bengaluru", Point(12.97, 77.59))


def check(
    *,
    now: datetime = NOON,
    lines: Sequence[tuple[FakeDish, int]] = ((FakeDish(), 1),),
    unit: int = 10000,
    restaurant: FakeRestaurant | None = None,
    where: Placement | None = HOME,
    constraints: SessionConstraints | None = None,
    profile: tuple[Diet, list[str]] = (Diet.NONVEG, []),
    budget: int | None = None,
) -> Any:
    c = constraints or SessionConstraints()
    guard = GuardrailService(DeliveryParams(), PricingParams(), now)
    return guard.check_cart(
        rules=c.rules(profile_diet=profile[0], profile_allergens=profile[1]),
        constraints=c,
        restaurant=restaurant or FakeRestaurant(),
        lines=lines,
        totals=price([(unit, q) for _, q in lines], PricingParams()),
        where=where,
        profile_budget_paise=budget,
    )


def codes(result: Any) -> list[ErrorCode]:
    return [p.code for p in result.problems]


def test_clean_cart_has_no_problems() -> None:
    r = check()
    assert r.problems == [] and r.budget_status is BudgetStatus.WITHIN and r.eta_min == 15


def test_diet_and_allergen_problems_name_the_dish() -> None:
    chicken = FakeDish(id="D9", name="Chicken Tikka", veg_type="nonveg", allergens=["dairy"])
    r = check(lines=[(chicken, 1)], profile=(Diet.VEG, ["dairy"]))
    assert codes(r) == [ErrorCode.DIET_CONFLICT, ErrorCode.ALLERGEN_CONFLICT]
    assert all(p.dish_id == "D9" for p in r.problems)


def test_closed_by_flag_and_by_hours() -> None:
    assert codes(check(restaurant=FakeRestaurant(is_open=False))) == [ErrorCode.RESTAURANT_CLOSED]
    late = check(now=LATE)
    assert codes(late) == [ErrorCode.RESTAURANT_CLOSED] and "opens at 10:00" in late.problems[0].message


def test_out_of_range() -> None:
    assert codes(check(where=Placement("Mumbai", Point(19.07, 72.88)))) == [ErrorCode.OUT_OF_DELIVERY_RANGE]
    far = Placement("Bengaluru", Point(13.12, 77.59))  # ~16.7 km straight, ~21.7 road km
    assert codes(check(where=far)) == [ErrorCode.OUT_OF_DELIVERY_RANGE]
    assert codes(check(where=None)) == [ErrorCode.OUT_OF_DELIVERY_RANGE]


def test_eta_uses_the_slowest_item() -> None:
    lines = [(FakeDish(id="A", prep_time_min=10), 1), (FakeDish(id="B", prep_time_min=30), 1)]
    c = SessionConstraints.build(max_eta_min=25)
    r = check(lines=lines, constraints=c)
    assert r.eta_min == 30 and codes(r) == [ErrorCode.ETA_EXCEEDED]
    assert codes(check(lines=lines[:1], constraints=c)) == []


@pytest.mark.parametrize(("units", "ok"), [(2, True), (3, False)])
def test_max_total_is_a_hard_cap(units: int, ok: bool) -> None:
    c = SessionConstraints.build(max_total_paise=20000)
    r = check(lines=[(FakeDish(), units)], constraints=c)
    assert (codes(r) == []) is ok
    if not ok:
        assert codes(r) == [ErrorCode.OVER_BUDGET] and r.budget_status is BudgetStatus.OVER_REQUEST_BUDGET


@pytest.mark.parametrize(("unit", "needs_ack"), [(50000, False), (50100, True)])
def test_profile_budget_is_soft(unit: int, needs_ack: bool) -> None:
    r = check(unit=unit, budget=50000)
    assert r.problems == []  # never a refusal
    assert r.requires_budget_ack is needs_ack
    assert r.budget_status is (BudgetStatus.OVER_PROFILE_BUDGET if needs_ack else BudgetStatus.WITHIN)
    assert any("budget_ack" in w for w in r.warnings) is needs_ack


@pytest.mark.parametrize(("unit", "needs_ack"), [(199_999, False), (200_000, False), (200_001, True)])
def test_high_value_flag(unit: int, needs_ack: bool) -> None:
    r = check(unit=unit)
    assert r.requires_high_value_ack is needs_ack
    assert any("high_value_ack" in w for w in r.warnings) is needs_ack
