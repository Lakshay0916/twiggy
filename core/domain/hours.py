"""Opening hours. Dataset format: ``HH:MM-HH:MM``; a close at or before the open crosses midnight.

All checks run on Asia/Kolkata wall-clock time. Windows are half-open: a restaurant is
open *at* its opening minute and closed *at* its closing minute. ``18:00-02:00`` is open
from 18:00 to 23:59 and from 00:00 to 01:59. A close equal to the open (``10:00-10:00``)
means open around the clock.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import TypedDict

from core.domain.clock import to_ist

_WINDOW = re.compile(r"^\s*([01]\d|2[0-3]):([0-5]\d)\s*-\s*([01]\d|2[0-3]|24):([0-5]\d)\s*$")


class Window(TypedDict):
    open: str
    close: str


# parsed windows, or the plain dicts stored in the database
WindowLike = Window | Mapping[str, str]


def parse_open_hours(value: str) -> list[Window]:
    """Parse ``"10:00-23:00"`` (or several windows separated by ``,`` / ``;``)."""
    windows: list[Window] = []
    for part in re.split(r"[,;]", value):
        m = _WINDOW.match(part)
        if not m:
            raise ValueError(f"bad open_hours window {part!r}")
        oh, om, ch, cm = m.groups()
        if ch == "24" and cm != "00":
            raise ValueError(f"bad open_hours window {part!r}")
        windows.append(Window(open=f"{oh}:{om}", close=f"{ch}:{cm}"))
    if not windows:
        raise ValueError("empty open_hours")
    return windows


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _in_window(window: WindowLike, minute: int) -> bool:
    start, end = _minutes(window["open"]), _minutes(window["close"])
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end  # crosses midnight (or 24h when start == end)


def is_open_at(windows: Iterable[WindowLike], now: datetime) -> bool:
    """Whether the hours include ``now`` (any aware datetime; compared in IST)."""
    local = to_ist(now)
    minute = local.hour * 60 + local.minute
    return any(_in_window(w, minute) for w in windows)


def is_open(*, flag: bool, windows: Iterable[WindowLike], now: datetime) -> bool:
    """Open now = the dataset's ``is_open`` flag AND the current IST time is inside the hours."""
    return flag and is_open_at(windows, now)


def next_opening(windows: Iterable[WindowLike], now: datetime) -> str | None:
    """The next opening time (``HH:MM`` IST) after ``now``, or None if there are no windows."""
    local = to_ist(now)
    minute = local.hour * 60 + local.minute
    opens = sorted({_minutes(w["open"]) for w in windows})
    if not opens:
        return None
    later = [o for o in opens if o > minute]
    nxt = later[0] if later else opens[0]
    return f"{nxt // 60:02d}:{nxt % 60:02d}"
