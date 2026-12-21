"""Injectable clock. Domain code must never call datetime.now() directly."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


class Clock(Protocol):
    def now(self) -> datetime:
        """Current time, timezone-aware (UTC)."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FrozenClock:
    """Test/eval clock: fixed until advanced explicitly."""

    def __init__(self, at: datetime) -> None:
        if at.tzinfo is None:
            raise ValueError("FrozenClock needs a timezone-aware datetime")
        self._at = at.astimezone(UTC)

    def now(self) -> datetime:
        return self._at

    def set(self, at: datetime) -> None:
        if at.tzinfo is None:
            raise ValueError("FrozenClock needs a timezone-aware datetime")
        self._at = at.astimezone(UTC)

    def advance(self, delta: timedelta) -> None:
        self._at += delta


class OffsetClock:
    """Real time shifted by a fixed offset: it keeps ticking, but reads a chosen wall-clock
    time. Evals use it to run "at lunchtime" whatever the real time is."""

    def __init__(self, offset: timedelta) -> None:
        self.offset = offset

    @classmethod
    def starting_at_ist(cls, hh: int, mm: int = 0, *, real: datetime | None = None) -> OffsetClock:
        real = real or datetime.now(UTC)
        target = real.astimezone(IST).replace(hour=hh, minute=mm, second=0, microsecond=0)
        return cls(target - real)

    def now(self) -> datetime:
        return datetime.now(UTC) + self.offset


def to_ist(at: datetime) -> datetime:
    if at.tzinfo is None:
        raise ValueError("naive datetime: domain times must be timezone-aware")
    return at.astimezone(IST)
