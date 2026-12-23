"""Current weather from Open-Meteo (https://open-meteo.com: free, no API key).

Asked for a city centroid only (``suggestions.city_point``), never a user's address, and
cached per city for ``ttl`` on the injectable clock. Any failure (timeout, HTTP error, a
reply that doesn't parse) returns None and is cached briefly, so suggestions fall back to
time of day without waiting on a broken service at every request.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from core.domain.geo import Point
from core.domain.suggestions import Weather, classify

log = logging.getLogger(__name__)

FAILURE_TTL = timedelta(minutes=5)


class OpenMeteo:
    def __init__(
        self,
        url: str,
        *,
        ttl: timedelta = timedelta(minutes=30),
        timeout_sec: float = 3.0,
        client: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.url = url
        self.ttl = ttl
        self.timeout_sec = timeout_sec
        self._client = client or (lambda: httpx.AsyncClient(timeout=timeout_sec))
        self._cache: dict[str, tuple[datetime, Weather | None]] = {}
        self._lock = asyncio.Lock()
        self.calls = 0  # requests actually sent (tests check the cache with it)

    async def current(self, city: str, point: Point, now: datetime) -> Weather | None:
        async with self._lock:  # one request per city at a time, then everyone reads the cache
            cached = self._cache.get(city)
            if cached:
                at, weather = cached
                if now - at < (self.ttl if weather else FAILURE_TTL):
                    return weather
            weather = await self._fetch(city, point)
            self._cache[city] = (now, weather)
            return weather

    async def _fetch(self, city: str, point: Point) -> Weather | None:
        params: dict[str, Any] = {
            "latitude": point.lat,
            "longitude": point.lng,
            "current": "temperature_2m,precipitation,weather_code",
            "timezone": "Asia/Kolkata",
        }
        self.calls += 1
        try:
            async with self._client() as client:
                resp = await asyncio.wait_for(client.get(self.url, params=params), self.timeout_sec)
                resp.raise_for_status()
                cur = resp.json()["current"]
                temp, rain, code = (
                    float(cur["temperature_2m"]),
                    float(cur["precipitation"]),
                    int(cur["weather_code"]),
                )
                return Weather(
                    city=city,
                    condition=classify(weather_code=code, temperature_c=temp, precipitation_mm=rain),
                    temperature_c=round(temp, 1),
                    precipitation_mm=round(rain, 1),
                    weather_code=code,
                    observed_at=str(cur.get("time", "")),
                )
        except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError) as e:
            log.warning("weather for %s unavailable: %s", city, e or type(e).__name__)
            return None
