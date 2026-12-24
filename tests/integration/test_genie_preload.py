"""GENIE_PRELOAD: Genie is built while the app starts, and a failed preload never stops the start."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from core.app import create_app
from core.config import Settings
from genie.api import GenieService
from tests.fakes import FakeChat
from tests.integration.test_genie_graph import ScriptedExtractor


def service(app: Any) -> GenieService:
    svc: GenieService = app.state.genie
    return svc


async def test_preload_builds_genie_before_the_app_serves(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"genie_preload": True}), web_dist=None)
    svc = service(app)
    svc.configure(chat=FakeChat([]), extractor=ScriptedExtractor({}))  # real Postgres checkpointer
    async with app.router.lifespan_context(app):
        assert svc._graph is not None  # built during startup, not on the first chat
        assert svc._pool is not None
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            assert (await c.get("/health")).status_code == 200
    await app.state.engine.dispose()


async def test_preload_is_off_by_default(settings: Settings) -> None:
    app = create_app(settings, web_dist=None)
    svc = service(app)
    svc.configure(chat=FakeChat([]), extractor=ScriptedExtractor({}))
    async with app.router.lifespan_context(app):
        assert svc._graph is None
    await app.state.engine.dispose()


async def test_without_a_model_the_app_still_starts(settings: Settings) -> None:
    unconfigured = settings.model_copy(
        update={"genie_preload": True, "llm_model": "", "llm_api_key": "", "groq_api_key": ""}
    )
    app = create_app(unconfigured, web_dist=None)
    async with app.router.lifespan_context(app):
        assert service(app)._graph is None
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            assert (await c.get("/health")).status_code == 200
    await app.state.engine.dispose()


async def test_a_slow_preload_gives_up_and_genie_builds_on_first_use(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings, web_dist=None)
    svc = service(app)

    async def hangs() -> Any:
        await asyncio.sleep(10)

    monkeypatch.setattr(svc, "graph", hangs)
    assert await svc.preload(0.05) is False


async def test_a_failing_preload_is_logged_not_raised(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings, web_dist=None)
    svc = service(app)

    async def breaks() -> Any:
        raise OSError("database unreachable")

    monkeypatch.setattr(svc, "graph", breaks)
    assert await svc.preload(5) is False
