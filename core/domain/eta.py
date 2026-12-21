"""Delivery distance and ETA: pure functions, no I/O.

The dataset README defines ETA as "prep_minutes + travel time from the restaurant to the
user's address" (docs/DATA_NOTES.md §5). It doesn't give a speed or road factor, so:

    road_km    = haversine(user, restaurant) * road_factor          (1.3)
    travel_min = road_km / speed_kmph * 60                           (20 km/h)
    eta_min    = prep_min + pickup_buffer_min + ceil(travel_min)     (buffer 0)

A restaurant's ETA uses the median prep time of its dishes; a cart's uses the slowest
item. Restaurants more than ``max_delivery_km`` road km away are not deliverable.
All constants come from ``core.config.Settings`` and are documented in ARCHITECTURE.md.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass

from core.domain.geo import Point, haversine_km


@dataclass(frozen=True)
class DeliveryParams:
    road_factor: float = 1.3
    speed_kmph: float = 20.0
    pickup_buffer_min: int = 0
    max_delivery_km: float = 16.0

    def __post_init__(self) -> None:
        if self.road_factor < 1 or self.speed_kmph <= 0 or self.pickup_buffer_min < 0:
            raise ValueError("invalid delivery parameters")
        if self.max_delivery_km <= 0:
            raise ValueError("max_delivery_km must be positive")


def road_km(user: Point, restaurant: Point, params: DeliveryParams) -> float:
    return haversine_km(user, restaurant) * params.road_factor


def travel_min(distance_road_km: float, params: DeliveryParams) -> int:
    return math.ceil(round(distance_road_km / params.speed_kmph * 60, 9))


def deliverable(distance_road_km: float, params: DeliveryParams) -> bool:
    return distance_road_km <= params.max_delivery_km


def eta_min(prep_min: int, distance_road_km: float, params: DeliveryParams) -> int:
    if prep_min < 0:
        raise ValueError("prep time can't be negative")
    return prep_min + params.pickup_buffer_min + travel_min(distance_road_km, params)


def restaurant_prep_min(dish_prep_times: Iterable[int]) -> int:
    """Median prep time of a restaurant's dishes, rounded up to a whole minute."""
    times = list(dish_prep_times)
    if not times:
        raise ValueError("restaurant has no dishes")
    return math.ceil(statistics.median(times))


def cart_prep_min(item_prep_times: Iterable[int]) -> int:
    """A cart is ready when its slowest item is."""
    times = list(item_prep_times)
    if not times:
        raise ValueError("cart is empty")
    return max(times)
