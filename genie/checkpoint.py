"""Genie's conversation store: LangGraph's Postgres checkpointer, keyed by thread id, in the
app's own database. Conversations survive restarts; the token is never part of what's saved."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import make_url


def psycopg_url(database_url: str) -> str:
    """The app's SQLAlchemy URL (``postgresql+asyncpg://...?ssl=require``) for psycopg."""
    url = make_url(database_url).set(drivername="postgresql")
    query = dict(url.query)
    if "ssl" in query:  # asyncpg spells it ssl=, libpq sslmode=
        query["sslmode"] = query.pop("ssl")
    return url.set(query=query).render_as_string(hide_password=False)


@contextlib.asynccontextmanager
async def postgres_checkpointer(database_url: str) -> AsyncIterator[Any]:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(psycopg_url(database_url)) as saver:
        await saver.setup()  # creates LangGraph's checkpoint tables if missing (idempotent)
        yield saver


async def open_pooled_saver(database_url: str, *, max_size: int = 10) -> tuple[Any, Any]:
    """A checkpointer on a connection pool, for the web app (many concurrent chats).
    Returns ``(pool, saver)``; close the pool on shutdown."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        psycopg_url(database_url),
        max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    await pool.open()
    saver = AsyncPostgresSaver(pool)
    await saver.setup()
    return pool, saver


async def setup_checkpointer(database_url: str) -> None:
    """Create or upgrade the checkpoint tables. Run at container start, before serving
    (``scripts/start.sh``): LangGraph's migrations include ``CREATE INDEX CONCURRENTLY``, which
    waits for every older transaction, so it must not first run inside a request (F26)."""
    async with postgres_checkpointer(database_url):
        pass  # entering it runs the (idempotent) setup


def main(timeout_sec: float = 90.0) -> None:
    """The start step. It never blocks the deploy: if setup waits too long (an older instance
    still holds transactions during a rolling deploy), the app starts anyway and Genie
    finishes the setup on first use, which is safe now that no request holds a transaction."""
    import asyncio

    from core.config import get_settings

    try:
        asyncio.run(asyncio.wait_for(setup_checkpointer(get_settings().database_url), timeout_sec))
        print("checkpoint tables ready")
    except TimeoutError:
        print(f"checkpoint setup still waiting after {timeout_sec:.0f}s; Genie will finish it on first use")


if __name__ == "__main__":
    main()
