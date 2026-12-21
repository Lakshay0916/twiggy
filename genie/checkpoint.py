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
