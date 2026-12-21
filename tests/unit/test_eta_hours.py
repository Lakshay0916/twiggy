"""ETA arithmetic, the delivery cap, and opening hours (IST, past-midnight, boundaries)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from core.domain import eta
from core.domain.clock import IST
from core.domain.geo import Point, haversine_km
from core.domain.hours import is_open, is_open_at, next_opening, parse_open_hours

P = eta.DeliveryParams()  # 1.3 road factor, 20 km/h, buffer 0, cap 16 km

# ------------------------------------------------------------------------- ETA


def test_known_coordinates_give_expected_minutes() -> None:
    # 0.05 deg of latitude ~ 5.56 km straight line -> 7.23 road km -> 21.7 min -> 22
    user, rest = Point(12.95, 77.59), Point(13.00, 77.59)
    straight = haversine_km(user, rest)
    assert 5.55 < straight < 5.57
    road = eta.road_km(user, rest, P)
    assert road == pytest.approx(straight * 1.3)
    assert eta.travel_min(road, P) == 22
    assert eta.eta_min(15, road, P) == 37


def test_travel_rounds_up_but_not_on_exact_minutes() -> None:
    assert eta.travel_min(0, P) == 0
    assert eta.travel_min(10.0, P) == 30  # exactly 30 min, no float drift to 31
    assert eta.travel_min(10.01, P) == 31
    assert eta.travel_min(1 / 3, P) == 1  # 0.333 km = 1.0 min


def test_buffer_and_speed_are_configurable() -> None:
    p = eta.DeliveryParams(road_factor=1.0, speed_kmph=30, pickup_buffer_min=5)
    assert eta.eta_min(10, 15.0, p) == 10 + 5 + 30


def test_delivery_cap_is_inclusive() -> None:
    assert eta.deliverable(16.0, P)
    assert not eta.deliverable(16.01, P)
    assert eta.deliverable(7.9, eta.DeliveryParams(max_delivery_km=8))
    assert not eta.deliverable(8.1, eta.DeliveryParams(max_delivery_km=8))


def test_restaurant_uses_median_prep_and_cart_uses_slowest_item() -> None:
    assert eta.restaurant_prep_min([10, 30, 20]) == 20
    assert eta.restaurant_prep_min([10, 15]) == 13  # 12.5 rounds up
    assert eta.cart_prep_min([10, 30, 20]) == 30
    with pytest.raises(ValueError):
        eta.restaurant_prep_min([])
    with pytest.raises(ValueError):
        eta.cart_prep_min([])
    with pytest.raises(ValueError):
        eta.eta_min(-1, 1.0, P)


@pytest.mark.parametrize(
    "kwargs",
    [{"road_factor": 0.9}, {"speed_kmph": 0}, {"pickup_buffer_min": -1}, {"max_delivery_km": 0}],
)
def test_invalid_params_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        eta.DeliveryParams(**kwargs)  # type: ignore[arg-type]


# ----------------------------------------------------------------------- hours


def ist(h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, 21, h, m, tzinfo=IST)


DAY = parse_open_hours("10:00-23:00")
NIGHT = parse_open_hours("18:00-02:00")


@pytest.mark.parametrize(
    ("hours", "at", "expected"),
    [
        (DAY, ist(9, 59), False),  # before opening
        (DAY, ist(10, 0), True),  # opening minute is open
        (DAY, ist(22, 59), True),
        (DAY, ist(23, 0), False),  # closing minute is closed
        (DAY, ist(23, 30), False),  # after closing
        (DAY, ist(0, 30), False),
        (NIGHT, ist(17, 59), False),
        (NIGHT, ist(18, 0), True),
        (NIGHT, ist(23, 59), True),
        (NIGHT, ist(0, 0), True),  # past midnight
        (NIGHT, ist(1, 59), True),
        (NIGHT, ist(2, 0), False),
        (NIGHT, ist(12, 0), False),
    ],
)
def test_is_open_at(hours: list[dict[str, str]], at: datetime, expected: bool) -> None:
    assert is_open_at(hours, at) is expected


def test_is_open_uses_ist_whatever_the_input_zone() -> None:
    # 04:30 UTC == 10:00 IST; 17:30 UTC == 23:00 IST
    assert is_open_at(DAY, datetime(2026, 12, 21, 4, 30, tzinfo=UTC))
    assert not is_open_at(DAY, datetime(2026, 12, 21, 4, 29, tzinfo=UTC))
    assert not is_open_at(DAY, datetime(2026, 12, 21, 17, 30, tzinfo=UTC))
    new_york = timezone(timedelta(hours=-5))
    assert is_open_at(DAY, datetime(2026, 12, 20, 23, 30, tzinfo=new_york))  # 10:00 IST next day
    with pytest.raises(ValueError, match="naive"):
        is_open_at(DAY, datetime(2026, 12, 21, 12, 0))


def test_special_windows() -> None:
    assert is_open_at(parse_open_hours("00:00-24:00"), ist(23, 59))
    assert is_open_at(parse_open_hours("10:00-10:00"), ist(3, 0))  # same open/close = all day
    split = parse_open_hours("08:00-11:00, 18:00-22:00")
    assert is_open_at(split, ist(9)) and is_open_at(split, ist(19))
    assert not is_open_at(split, ist(14))


def test_flag_overrides_hours() -> None:
    assert is_open(flag=True, windows=DAY, now=ist(12))
    assert not is_open(flag=False, windows=DAY, now=ist(12))
    assert not is_open(flag=True, windows=DAY, now=ist(23, 30))


def test_next_opening() -> None:
    assert next_opening(DAY, ist(8)) == "10:00"
    assert next_opening(DAY, ist(23, 30)) == "10:00"  # tomorrow
    assert next_opening(NIGHT, ist(12)) == "18:00"
    assert next_opening(parse_open_hours("08:00-11:00, 18:00-22:00"), ist(14)) == "18:00"
    assert next_opening([], ist(12)) is None
