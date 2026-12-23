"""Shared fixtures.

Integration tests run against a dedicated ``twiggy_test`` database that is dropped,
migrated with Alembic (proving ``upgrade head`` works on an empty DB) and seeded
once per test session. Unit tests don't touch the database.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from core.app import create_app
from core.config import Settings, get_settings
from core.db.session import make_engine
from core.domain.clock import FrozenClock
from core.seed.load_dataset import download_dataset, seed
from tests.helpers import Raw

ROOT = Path(__file__).resolve().parents[1]
TEST_DB = "twiggy_test"
# Monday 21 Dec 2026, 12:30 IST: lunchtime. Every 10:00-23:00 restaurant with is_open=true is
# open; the twelve 18:00-02:00 ones are closed.
DEFAULT_NOW = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)


async def _recreate_database(admin_url: str, name: str) -> None:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    await engine.dispose()


async def _seed(url: str, dataset_dir: Path) -> None:
    engine = make_engine(url)
    try:
        await seed(engine, dataset_dir)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def dataset_dir() -> Path:
    settings = get_settings()
    path = ROOT / settings.dataset_dir
    if not (path / "restaurants.json").exists():
        download_dataset(settings.dataset_url, path)
    return path


@pytest.fixture(scope="session")
def raw(dataset_dir: Path) -> Raw:
    rs = json.loads((dataset_dir / "restaurants.json").read_text())
    ds = json.loads((dataset_dir / "dishes.json").read_text())
    return Raw({r["id"]: r for r in rs}, ds)


@pytest.fixture(scope="session")
def test_db_url(dataset_dir: Path) -> str:
    base = make_url(os.environ.get("DATABASE_URL") or get_settings().database_url)
    url = base.set(database=TEST_DB).render_as_string(hide_password=False)
    asyncio.run(_recreate_database(base.render_as_string(hide_password=False), TEST_DB))

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")

    asyncio.run(_seed(url, dataset_dir))
    return url


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock(DEFAULT_NOW)


@pytest.fixture
def settings(test_db_url: str) -> Settings:
    return Settings(
        database_url=test_db_url,
        jwt_secret="test-secret-0123456789abcdef0123456789",
        eval_token_rate_per_hour=1000,
        sim_enabled=False,  # tests drive the simulator with Simulator.tick and a frozen clock
        weather_enabled=False,  # no network in tests; suggestion tests pass a stub weather source
    )


@pytest.fixture
async def app(settings: Settings, clock: FrozenClock) -> AsyncIterator[FastAPI]:
    application = create_app(settings, clock)
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ------------------------------------------------------------- live server (MCP)


@dataclass
class LiveServer:
    base_url: str
    mcp_url: str
    clock: FrozenClock
    app: FastAPI


@pytest.fixture(scope="session")
async def live_server(test_db_url: str) -> AsyncIterator[LiveServer]:
    """The real app under uvicorn on a free port, so the MCP session manager runs in its
    lifespan and the official MCP client talks Streamable HTTP to it."""
    import uvicorn

    clock = FrozenClock(DEFAULT_NOW)
    settings = Settings(
        database_url=test_db_url,
        jwt_secret="test-secret-0123456789abcdef0123456789",
        eval_token_rate_per_hour=100_000,
        sim_enabled=False,
        weather_enabled=False,
    )
    application = create_app(settings, clock)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()  # surface a startup failure instead of spinning
        await asyncio.sleep(0.02)
    base = f"http://127.0.0.1:{port}"
    try:
        yield LiveServer(base, f"{base}/mcp", clock, application)
    finally:
        server.should_exit = True
        await task


@pytest.fixture
def live(live_server: LiveServer) -> Iterator[LiveServer]:
    """The live server with its clock reset to lunchtime before and after each test."""
    live_server.clock.set(DEFAULT_NOW)
    yield live_server
    live_server.clock.set(DEFAULT_NOW)
