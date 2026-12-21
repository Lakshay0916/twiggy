"""In-process sliding-window rate limiter (per key, e.g. client IP).

Single-instance only; with several instances the effective limit is N x limit, which
is acceptable for the generous eval-token limit. Move to Postgres/Redis if needed.
"""

from __future__ import annotations

from collections import deque
from datetime import timedelta

from fastapi import Request

from core.domain.clock import Clock
from core.domain.errors import DomainError, ErrorCode


class SlidingWindowLimiter:
    def __init__(self, limit: int, window: timedelta, clock: Clock) -> None:
        self.limit = limit
        self.window = window
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str) -> None:
        now = self.clock.now().timestamp()
        cutoff = now - self.window.total_seconds()
        q = self._hits.setdefault(key, deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= self.limit:
            retry = int(q[0] - cutoff) + 1
            raise DomainError(ErrorCode.RATE_LIMITED, "too many requests", f"Retry in {retry} seconds")
        q.append(now)
        if len(self._hits) > 50_000:  # crude memory bound
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > cutoff}


def client_ip(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
