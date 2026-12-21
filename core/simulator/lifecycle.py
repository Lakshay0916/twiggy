"""Order-lifecycle simulator and the in-process pub/sub that feeds SSE.

``Simulator.tick`` advances every due order (``orders.advance_due``), commits, then
publishes each status change on the ``OrderBus``. ``run`` calls it on a timer from the
FastAPI lifespan. Tests leave the timer off and call ``tick`` with a frozen clock.

The bus is per-process. ``order_updates`` therefore also re-reads the order from the
database every ``poll_sec``, so a stream still sees changes made by another instance.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.db.models import User
from core.domain import orders
from core.domain.clock import Clock

log = logging.getLogger("twiggy.simulator")


class OrderBus:
    def __init__(self) -> None:
        self._subs: dict[uuid.UUID, set[asyncio.Queue[orders.StatusChange]]] = defaultdict(set)

    @contextlib.contextmanager
    def subscribe(self, order_id: uuid.UUID) -> Iterator[asyncio.Queue[orders.StatusChange]]:
        q: asyncio.Queue[orders.StatusChange] = asyncio.Queue()
        self._subs[order_id].add(q)
        try:
            yield q
        finally:
            self._subs[order_id].discard(q)
            if not self._subs[order_id]:
                del self._subs[order_id]

    def publish(self, change: orders.StatusChange) -> None:
        for q in list(self._subs.get(change.order_id, ())):
            q.put_nowait(change)

    def subscriber_count(self, order_id: uuid.UUID) -> int:
        return len(self._subs.get(order_id, ()))


class Simulator:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        clock: Clock,
        bus: OrderBus,
        *,
        tick_sec: float = 2.0,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.clock = clock
        self.bus = bus
        self.tick_sec = tick_sec
        self._task: asyncio.Task[None] | None = None

    async def tick(self) -> list[orders.StatusChange]:
        async with self.sessionmaker() as session:
            changes = await orders.advance_due(session, self.clock.now())
            await session.commit()
        for change in changes:
            self.bus.publish(change)
        return changes

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # keep the loop alive; the next tick retries
                log.exception("simulator tick failed")
            await asyncio.sleep(self.tick_sec)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="order-simulator")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


@dataclass(frozen=True)
class Update:
    status: orders.OrderStatus
    view: orders.TrackView


async def order_updates(
    sessionmaker: async_sessionmaker[AsyncSession],
    bus: OrderBus,
    clock: Clock,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    *,
    poll_sec: float = 5.0,
) -> AsyncIterator[Update]:
    """The order's current state, then one update per status change, ending at a terminal
    status. Ownership must be checked by the caller before streaming starts."""

    async def load() -> orders.TrackView:
        async with sessionmaker() as session:
            user = await session.get(User, user_id)
            assert user is not None
            return await orders.track_order(session, user, order_id, now=clock.now())

    with bus.subscribe(order_id) as queue:
        view = await load()
        last = view.status
        yield Update(last, view)
        while last not in orders.TERMINAL:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(queue.get(), timeout=poll_sec)
            view = await load()
            if view.status != last:
                last = view.status
                yield Update(last, view)
