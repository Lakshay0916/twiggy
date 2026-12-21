"""Shared fixtures.

Integration tests run against a dedicated ``twiggy_test`` database that is dropped,
migrated with Alembic (proving ``upgrade head`` works on an empty DB) and seeded
once per test session. Unit tests don't touch the database.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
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
