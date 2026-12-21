"""Guardrails: the single place that decides whether a dish or a cart is allowed.

* ``dish_violations`` decides diet and allergen safety for one dish. Search counts, menus,
  the cart and checkout all use it.
* ``SessionConstraints`` are request-level rules saved on a cart (stricter diet, extra
  allergens, ``max_total``, ``max_eta_min``). They can only *add* restrictions: merging
  never loosens a profile rule or an earlier constraint.
* ``GuardrailService`` checks a whole prospective cart (every item, opening hours,
  delivery range, ETA and the hard ``max_total`` cap) and computes the budget status.
  It is pure: callers load the rows and pass them in.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from core.domain import eta, hours
from core.domain.allergens import normalize_allergens
from core.domain.diet import Diet, dish_allowed, parse_diet, stricter
from core.domain.errors import DomainError, ErrorCode
from core.domain.geo import Point
from core.domain.pricing import PricingParams, Totals, high_value, inr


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


# --------------------------------------------------------- session constraints


@dataclass(frozen=True)
class SessionConstraints:
    """Request-level rules that live on the cart. ``tighten`` only ever narrows them."""

    diet: Diet | None = None
    avoid: frozenset[str] = frozenset()
    max_total_paise: int | None = None
    max_eta_min: int | None = None

    @classmethod
    def build(
        cls,
        *,
        diet: Diet | None = None,
        avoid: Iterable[str] = (),
        max_total_paise: int | None = None,
        max_eta_min: int | None = None,
    ) -> SessionConstraints:
        if max_total_paise is not None and max_total_paise <= 0:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "max_total must be greater than 0")
        if max_eta_min is not None and max_eta_min <= 0:
            raise DomainError(ErrorCode.VALIDATION_ERROR, "max_eta_min must be greater than 0")
        return cls(diet, frozenset(normalize_allergens(avoid)), max_total_paise, max_eta_min)

    def tighten(self, other: SessionConstraints) -> SessionConstraints:
        def low(a: int | None, b: int | None) -> int | None:
            return b if a is None else a if b is None else min(a, b)

        diet = (
            other.diet
            if self.diet is None
            else self.diet
            if other.diet is None
            else stricter(self.diet, other.diet)
        )
        return SessionConstraints(
            diet=diet,
            avoid=self.avoid | other.avoid,
            max_total_paise=low(self.max_total_paise, other.max_total_paise),
            max_eta_min=low(self.max_eta_min, other.max_eta_min),
        )

    def rules(self, *, profile_diet: Diet, profile_allergens: Iterable[str]) -> Rules:
        return Rules.merge(
            profile_diet=profile_diet,
            profile_allergens=profile_allergens,
            request_diet=self.diet,
            extra_avoid=self.avoid,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "diet": self.diet.value if self.diet else None,
            "avoid": sorted(self.avoid),
            "max_total_paise": self.max_total_paise,
            "max_eta_min": self.max_eta_min,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> SessionConstraints:
        data = data or {}
        diet = data.get("diet")
        return cls(
            diet=parse_diet(diet) if diet else None,
            avoid=frozenset(data.get("avoid") or ()),
            max_total_paise=data.get("max_total_paise"),
            max_eta_min=data.get("max_eta_min"),
        )


# ------------------------------------------------------------------ the service


class RestaurantFacts(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def city(self) -> str: ...
    @property
    def lat(self) -> float: ...
    @property
    def lng(self) -> float: ...
    @property
    def is_open(self) -> bool: ...
    @property
    def open_hours(self) -> Sequence[Mapping[str, Any]]: ...


class LineFacts(DishFacts, Protocol):
    @property
    def id(self) -> str: ...
    @property
    def prep_time_min(self) -> int: ...


@dataclass(frozen=True)
class Placement:
    """Where the user is, for delivery checks."""

    city: str
    point: Point


@dataclass(frozen=True)
class Availability:
    taking_orders: bool  # the dataset's is_open flag
    open_now: bool  # flag AND inside opening hours (IST)
    opens_at: str | None
    same_city: bool
    road_km: float | None
    deliverable: bool
    travel_min: int | None


class BudgetStatus(StrEnum):
    WITHIN = "within"
    OVER_PROFILE_BUDGET = "over_profile_budget"
    OVER_REQUEST_BUDGET = "over_request_budget"


@dataclass(frozen=True)
class Problem:
    code: ErrorCode
    message: str
    suggestion: str | None = None
    dish_id: str | None = None

    def error(self) -> DomainError:
        return DomainError(self.code, self.message, self.suggestion)


@dataclass(frozen=True)
class CartCheck:
    problems: list[Problem]
    budget_status: BudgetStatus
    eta_min: int | None
    warnings: list[str] = field(default_factory=list)
    requires_high_value_ack: bool = False
    requires_budget_ack: bool = False


class GuardrailService:
    def __init__(self, delivery: eta.DeliveryParams, pricing: PricingParams, now: datetime) -> None:
        self.delivery = delivery
        self.pricing = pricing
        self.now = now

    def availability(self, restaurant: RestaurantFacts, where: Placement | None) -> Availability:
        open_now = hours.is_open(flag=restaurant.is_open, windows=restaurant.open_hours, now=self.now)
        same_city = where is not None and where.city == restaurant.city
        road = (
            eta.road_km(where.point, Point(restaurant.lat, restaurant.lng), self.delivery)
            if where is not None and same_city
            else None
        )
        return Availability(
            taking_orders=restaurant.is_open,
            open_now=open_now,
            opens_at=None
            if open_now or not restaurant.is_open
            else hours.next_opening(restaurant.open_hours, self.now),
            same_city=same_city,
            road_km=road,
            deliverable=road is not None and eta.deliverable(road, self.delivery),
            travel_min=eta.travel_min(road, self.delivery) if road is not None else None,
        )

    def check_cart(
        self,
        *,
        rules: Rules,
        constraints: SessionConstraints,
        restaurant: RestaurantFacts | None,
        lines: Sequence[tuple[LineFacts, int]],
        totals: Totals,
        where: Placement | None,
        profile_budget_paise: int | None,
    ) -> CartCheck:
        """Every reason this (possibly prospective) cart may not be ordered, in priority order:
        diet and allergens per item, restaurant closed, out of range, ETA, then max_total."""
        problems: list[Problem] = []
        for dish, _qty in lines:
            for v in dish_violations(rules, dish):
                problems.append(
                    Problem(
                        v.code, v.detail, "Choose a dish that fits; get_menu only lists safe dishes.", dish.id
                    )
                )

        cart_eta: int | None = None
        if restaurant is not None and lines:
            avail = self.availability(restaurant, where)
            if not avail.taking_orders:
                problems.append(
                    Problem(
                        ErrorCode.RESTAURANT_CLOSED,
                        f"{restaurant.name} isn't taking orders right now",
                        "Pick another restaurant from search_restaurants.",
                    )
                )
            elif not avail.open_now:
                problems.append(
                    Problem(
                        ErrorCode.RESTAURANT_CLOSED,
                        f"{restaurant.name} is closed now; it opens at {avail.opens_at} IST",
                        "Pick a restaurant that is open now.",
                    )
                )
            if where is None:
                problems.append(
                    Problem(
                        ErrorCode.OUT_OF_DELIVERY_RANGE,
                        "you don't have a delivery address",
                        "Set an address in your profile first.",
                    )
                )
            elif not avail.same_city:
                problems.append(
                    Problem(
                        ErrorCode.OUT_OF_DELIVERY_RANGE,
                        f"{restaurant.name} is in {restaurant.city}; you're in {where.city}",
                        f"Search restaurants in {where.city} instead.",
                    )
                )
            elif not avail.deliverable:
                problems.append(
                    Problem(
                        ErrorCode.OUT_OF_DELIVERY_RANGE,
                        f"{restaurant.name} is {avail.road_km:.1f} km away, beyond the "
                        f"{self.delivery.max_delivery_km:g} km delivery radius",
                        "Pick a closer restaurant.",
                    )
                )
            if avail.travel_min is not None:
                prep = eta.cart_prep_min(d.prep_time_min for d, _ in lines)
                cart_eta = prep + self.delivery.pickup_buffer_min + avail.travel_min
                if constraints.max_eta_min is not None and cart_eta > constraints.max_eta_min:
                    problems.append(
                        Problem(
                            ErrorCode.ETA_EXCEEDED,
                            f"this cart would take about {cart_eta} min, "
                            f"over your {constraints.max_eta_min} min limit",
                            "Choose dishes with a shorter prep time or a closer restaurant.",
                        )
                    )

        limit = constraints.max_total_paise
        over_request = limit is not None and totals.total_paise > limit
        if over_request and limit is not None:
            problems.append(
                Problem(
                    ErrorCode.OVER_BUDGET,
                    f"the total would be {inr(totals.total_paise)}, over your {inr(limit)} limit",
                    "Lower the quantity or pick a cheaper dish. The limit can't be raised for this cart; "
                    "clear the cart to start a new order.",
                )
            )
        over_profile = profile_budget_paise is not None and totals.total_paise > profile_budget_paise
        status = (
            BudgetStatus.OVER_REQUEST_BUDGET
            if over_request
            else BudgetStatus.OVER_PROFILE_BUDGET
            if over_profile
            else BudgetStatus.WITHIN
        )

        warnings = [p.message for p in problems]
        if over_profile and profile_budget_paise is not None:
            warnings.append(
                f"The total {inr(totals.total_paise)} is over your usual budget of "
                f"{inr(profile_budget_paise)}; "
                "placing it needs the user's explicit OK (budget_ack)."
            )
        needs_high_value = high_value(totals.total_paise, self.pricing)
        if needs_high_value:
            warnings.append(
                f"The total is above {inr(self.pricing.high_value_threshold_paise)}; "
                "placing it needs a second, "
                "explicit confirmation from the user (high_value_ack)."
            )
        return CartCheck(
            problems=problems,
            budget_status=status,
            eta_min=cart_eta,
            warnings=warnings,
            requires_high_value_ack=needs_high_value,
            requires_budget_ack=over_profile,
        )
