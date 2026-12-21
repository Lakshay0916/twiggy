"""Diet matrix, geo, hours, clock, security and rate limiting."""

from datetime import UTC, datetime, timedelta

import pytest

from core.api.ratelimit import SlidingWindowLimiter
from core.domain.clock import IST, FrozenClock, SystemClock, to_ist
from core.domain.diet import Diet, dish_allowed, parse_diet, stricter
from core.domain.errors import DomainError, ErrorCode
from core.domain.geo import Point, centroid, haversine_km, in_city, localities, parse_city
from core.domain.hours import parse_open_hours
from core.security import create_jwt, decode_jwt, hash_password, hash_token, new_api_token, verify_password

# ------------------------------------------------------------------ diet matrix

#                 veg_type, egg,   jain   -> nonveg, eggetarian, veg, jain
DIET_CASES = [
    (("veg", False, True), (True, True, True, True)),
    (("veg", False, False), (True, True, True, False)),
    (("egg", True, False), (True, True, False, False)),
    (("nonveg", False, False), (True, False, False, False)),
    (("nonveg", True, False), (True, False, False, False)),
    (("mystery", False, True), (True, False, False, False)),
]


@pytest.mark.parametrize(("dish", "expected"), DIET_CASES)
def test_diet_matrix(dish: tuple[str, bool, bool], expected: tuple[bool, bool, bool, bool]) -> None:
    veg_type, egg, jain = dish
    got = tuple(
        dish_allowed(d, veg_type=veg_type, contains_egg=egg, jain_friendly=jain)
        for d in (Diet.NONVEG, Diet.EGGETARIAN, Diet.VEG, Diet.JAIN)
    )
    assert got == expected


def test_veg_with_egg_allergen_is_blocked_for_veg() -> None:
    assert not dish_allowed(Diet.VEG, veg_type="veg", contains_egg=True, jain_friendly=True)
    assert not dish_allowed(Diet.JAIN, veg_type="veg", contains_egg=True, jain_friendly=True)


@pytest.mark.parametrize(
    ("raw", "diet"),
    [
        ("veg", Diet.VEG),
        ("Vegetarian", Diet.VEG),
        ("non-veg", Diet.NONVEG),
        ("JAIN", Diet.JAIN),
        ("eggetarian", Diet.EGGETARIAN),
        ("non vegetarian", Diet.NONVEG),
    ],
)
def test_parse_diet(raw: str, diet: Diet) -> None:
    assert parse_diet(raw) is diet


def test_parse_diet_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="unknown diet"):
        parse_diet("vegan")


def test_stricter_never_loosens() -> None:
    assert stricter(Diet.NONVEG, Diet.VEG) is Diet.VEG
    assert stricter(Diet.JAIN, Diet.VEG) is Diet.JAIN
    assert stricter(Diet.EGGETARIAN, Diet.NONVEG) is Diet.EGGETARIAN


# ------------------------------------------------------------------------- geo


def test_haversine_known_distance() -> None:
    blr, bom = Point(12.9716, 77.5946), Point(19.0760, 72.8777)
    assert 835 < haversine_km(blr, bom) < 850
    assert haversine_km(blr, blr) == 0


def test_centroid_and_localities() -> None:
    pts = [Point(0, 0), Point(2, 0), Point(0, 2), Point(2, 2)]
    assert centroid(pts) == Point(1, 1)
    names = {loc.name: (loc.lat, loc.lng) for loc in localities("X", pts)}
    assert names["Central"] == (1, 1)
    assert names["North"] == (2, 1) and names["South"] == (0, 1)
    assert names["East"] == (1, 2) and names["West"] == (1, 0)
    with pytest.raises(ValueError):
        centroid([])


def test_in_city() -> None:
    c = Point(12.968, 77.587)
    assert in_city(Point(12.97, 77.59), c, 25)
    assert not in_city(Point(19.07, 72.87), c, 25)


@pytest.mark.parametrize(
    ("raw", "city"), [("bangalore", "Bengaluru"), ("Mumbai", "Mumbai"), ("new delhi", "Delhi")]
)
def test_parse_city(raw: str, city: str) -> None:
    assert parse_city(raw) == city


def test_parse_city_rejects_unserved() -> None:
    with pytest.raises(ValueError, match="doesn't deliver"):
        parse_city("Kolkata")


# ----------------------------------------------------------------------- hours


def test_parse_open_hours() -> None:
    assert parse_open_hours("10:00-23:00") == [{"open": "10:00", "close": "23:00"}]
    assert parse_open_hours("18:00-02:00") == [{"open": "18:00", "close": "02:00"}]
    assert len(parse_open_hours("08:00-11:00, 18:00-24:00")) == 2


@pytest.mark.parametrize("bad", ["", "10-23", "25:00-23:00", "10:00-24:30", "abc"])
def test_parse_open_hours_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_open_hours(bad)


# ----------------------------------------------------------------------- clock


def test_frozen_clock() -> None:
    t = datetime(2026, 1, 1, tzinfo=UTC)
    c = FrozenClock(t)
    assert c.now() == t
    c.advance(timedelta(minutes=5))
    assert c.now() == t + timedelta(minutes=5)
    c.set(t)
    assert c.now() == t
    assert to_ist(t).utcoffset() == timedelta(hours=5, minutes=30)
    assert to_ist(t).tzinfo == IST
    assert SystemClock().now().tzinfo is not None
    with pytest.raises(ValueError):
        FrozenClock(datetime(2026, 1, 1))


# -------------------------------------------------------------------- security


def test_passwords() -> None:
    h = hash_password("correct horse")
    assert verify_password(h, "correct horse")
    assert not verify_password(h, "wrong")
    assert not verify_password(None, "x")
    assert not verify_password("not-a-hash", "x")


def test_api_tokens_are_opaque_and_hashed() -> None:
    a, b = new_api_token(), new_api_token()
    assert a != b and a.startswith("twg_") and "." not in a
    assert hash_token(a) != a and len(hash_token(a)) == 64


SECRET = "k" * 32


def test_jwt_expiry_uses_injected_clock() -> None:
    import uuid

    uid = uuid.uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    tok = create_jwt(uid, secret=SECRET, now=now, ttl=timedelta(minutes=10))
    assert decode_jwt(tok, secret=SECRET, now=now) == uid
    assert decode_jwt(tok, secret=SECRET, now=now + timedelta(minutes=11)) is None
    assert decode_jwt(tok, secret=SECRET + "x", now=now) is None
    assert decode_jwt("garbage", secret=SECRET, now=now) is None


# ------------------------------------------------------------------ ratelimit


def test_sliding_window_limiter() -> None:
    clock = FrozenClock(datetime(2026, 1, 1, tzinfo=UTC))
    limiter = SlidingWindowLimiter(2, timedelta(hours=1), clock)
    limiter.hit("ip")
    limiter.hit("ip")
    with pytest.raises(DomainError) as e:
        limiter.hit("ip")
    assert e.value.code is ErrorCode.RATE_LIMITED
    limiter.hit("other-ip")
    clock.advance(timedelta(hours=1, seconds=1))
    limiter.hit("ip")
