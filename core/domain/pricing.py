"""Cart totals. Integer paise throughout.

* Menu prices **include** GST (``gst_percent``, default 5%). The GST inside the subtotal
  is reported as ``gst_included``; it is never added on top.
* A flat ``delivery_fee_paise`` (default 0) is added to any non-empty cart.
* ``total = subtotal + delivery_fee``. A per-request ``max_total`` caps this total.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class PricingParams:
    gst_percent: float = 5.0
    delivery_fee_paise: int = 0
    high_value_threshold_paise: int = 200_000

    def __post_init__(self) -> None:
        if not 0 <= self.gst_percent < 100 or self.delivery_fee_paise < 0:
            raise ValueError("invalid pricing parameters")
        if self.high_value_threshold_paise <= 0:
            raise ValueError("high_value_threshold_paise must be positive")


@dataclass(frozen=True)
class Totals:
    subtotal_paise: int
    delivery_fee_paise: int
    gst_included_paise: int
    total_paise: int


def price(lines: Iterable[tuple[int, int]], params: PricingParams) -> Totals:
    """Totals for ``(unit_price_paise, qty)`` lines."""
    subtotal = 0
    for unit, qty in lines:
        if unit < 0 or qty < 0:
            raise ValueError("negative price or quantity")
        subtotal += unit * qty
    fee = params.delivery_fee_paise if subtotal else 0
    gst = round(subtotal * params.gst_percent / (100 + params.gst_percent))
    return Totals(subtotal, fee, gst, subtotal + fee)


def high_value(total_paise: int, params: PricingParams) -> bool:
    """Strictly above the threshold (₹2,000.00 itself does not need the extra confirmation)."""
    return total_paise > params.high_value_threshold_paise


def inr(paise: int) -> str:
    """₹ with Indian digit grouping: 123456700 -> '₹12,34,567'; 14950 -> '₹149.50'."""
    whole, frac = divmod(abs(paise), 100)
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        digits = ",".join([g for g in (head, *groups) if g] + [tail])
    sign = "-" if paise < 0 else ""
    return f"{sign}₹{digits}" + (f".{frac:02d}" if frac else "")
