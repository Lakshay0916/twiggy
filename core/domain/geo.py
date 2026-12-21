"""Geography helpers: distance, city centroids and derived localities.

The dataset has no localities, so addresses are chosen from points *derived from the
dataset*: each city's centroid ("Central") plus the centroids of the restaurants
north / south / east / west of it. A browser-geolocated pin is also accepted if it
lies within ``max_radius_km`` of the city centroid.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

EARTH_RADIUS_KM = 6371.0088

CITIES: tuple[str, ...] = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")
_CITY_ALIASES: dict[str, str] = {
    **{c.lower(): c for c in CITIES},
    "bangalore": "Bengaluru",
    "bengalooru": "Bengaluru",
    "blr": "Bengaluru",
    "bombay": "Mumbai",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "madras": "Chennai",
    "poona": "Pune",
    "hyd": "Hyderabad",
    "secunderabad": "Hyderabad",
}


def parse_city(value: str) -> str:
    """Canonical city name. Raises ValueError for cities Twiggy doesn't serve."""
    key = " ".join(value.strip().lower().split())
    try:
        return _CITY_ALIASES[key]
    except KeyError:
        raise ValueError(f"Twiggy doesn't deliver in {value!r}; cities: {', '.join(CITIES)}") from None


@dataclass(frozen=True)
class Point:
    lat: float
    lng: float


@dataclass(frozen=True)
class Locality:
    city: str
    name: str
    lat: float
    lng: float


def haversine_km(a: Point, b: Point) -> float:
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp = p2 - p1
    dl = math.radians(b.lng - a.lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))


def centroid(points: Sequence[Point]) -> Point:
    if not points:
        raise ValueError("centroid of no points")
    return Point(
        lat=round(sum(p.lat for p in points) / len(points), 6),
        lng=round(sum(p.lng for p in points) / len(points), 6),
    )


def localities(city: str, points: Sequence[Point]) -> list[Locality]:
    """Central + N/S/E/W localities, each the centroid of restaurants on that side."""
    c = centroid(points)
    out = [Locality(city, "Central", c.lat, c.lng)]
    sides: tuple[tuple[str, list[Point]], ...] = (
        ("North", [p for p in points if p.lat > c.lat]),
        ("South", [p for p in points if p.lat < c.lat]),
        ("East", [p for p in points if p.lng > c.lng]),
        ("West", [p for p in points if p.lng < c.lng]),
    )
    for name, side in sides:
        if side:
            s = centroid(side)
            out.append(Locality(city, name, s.lat, s.lng))
    return out


def in_city(pin: Point, city_centroid: Point, max_radius_km: float) -> bool:
    return haversine_km(pin, city_centroid) <= max_radius_km
