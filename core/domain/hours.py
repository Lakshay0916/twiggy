"""Opening-hours parsing. Dataset format: ``HH:MM-HH:MM`` (end <= start crosses midnight).

``is_open_at`` is completed in Phase 2; parsing lives here so the seed validates it.
"""

from __future__ import annotations

import re
from typing import TypedDict

_WINDOW = re.compile(r"^\s*([01]\d|2[0-3]):([0-5]\d)\s*-\s*([01]\d|2[0-3]|24):([0-5]\d)\s*$")


class Window(TypedDict):
    open: str
    close: str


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
