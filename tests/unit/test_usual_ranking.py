"""Which past baskets count as usuals, and in what order (pure; no database)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from core.domain.usuals import HALF_LIFE_DAYS, PastOrder, rank_baskets, recency_weight

NOW = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)


def order(rid: str, items: dict[str, int], days_ago: float) -> PastOrder:
    return PastOrder(rid, tuple(items.items()), NOW - timedelta(days=days_ago))


def test_one_order_is_not_a_usual() -> None:
    assert rank_baskets([order("R1", {"D1": 1}, 1)], NOW) == []


def test_the_same_dishes_twice_make_a_usual_with_the_latest_quantities() -> None:
    [b] = rank_baskets([order("R1", {"D1": 1, "D2": 1}, 9), order("R1", {"D2": 3, "D1": 2}, 2)], NOW)
    assert (b.restaurant_id, b.times) == ("R1", 2)
    assert b.items == (("D1", 2), ("D2", 3))  # quantities from the latest order
    assert b.last_at == NOW - timedelta(days=2)


def test_a_different_dish_set_is_a_different_basket() -> None:
    past = [order("R1", {"D1": 1}, 1), order("R1", {"D1": 1, "D2": 1}, 2), order("R2", {"D1": 1}, 3)]
    assert rank_baskets(past, NOW) == []


def test_a_recent_habit_beats_an_old_one_with_more_orders() -> None:
    old = [order("OLD", {"D9": 1}, 200 + i) for i in range(4)]
    new = [order("NEW", {"D1": 1}, 1), order("NEW", {"D1": 1}, 3)]
    assert [b.restaurant_id for b in rank_baskets([*old, *new], NOW)] == ["NEW", "OLD"]


def test_more_orders_win_at_the_same_recency() -> None:
    a = [order("A", {"D1": 1}, d) for d in (1, 2)]
    b = [order("B", {"D2": 1}, d) for d in (1, 2, 3)]
    assert [x.restaurant_id for x in rank_baskets([*a, *b], NOW)] == ["B", "A"]


def test_the_weight_halves_every_half_life() -> None:
    assert recency_weight(NOW, NOW) == 1.0
    assert abs(recency_weight(NOW - timedelta(days=HALF_LIFE_DAYS), NOW) - 0.5) < 1e-9
    assert recency_weight(NOW + timedelta(days=1), NOW) == 1.0  # a future timestamp counts as now
