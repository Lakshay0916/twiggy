"""Genie over HTTP: ``POST /genie/chat`` (server-sent events) and ``GET /genie/threads/{id}``.

Runs against the live server, so Genie's tool calls go through the real ``/mcp`` endpoint
in-process, authenticated with the same credential the browser sent. The model is a fake.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from core.app import create_app, mount_spa
from genie.api import GenieService
from genie.slots import Slots
from tests.conftest import LiveServer
from tests.fakes import FakeChat, Step, call, say
from tests.integration.test_genie_graph import (
    REFERENCE,
    REFERENCE_SLOTS,
    YES,
    ScriptedExtractor,
    add_cheapest,
    new_token,
)

Event = tuple[str, Any]


async def chat(live: LiveServer, message: str, thread: uuid.UUID, **auth: Any) -> list[Event]:
    """One turn; the events as (name, data), in order."""
    events: list[Event] = []
    async with httpx.AsyncClient(base_url=live.base_url, timeout=30, **auth) as http:
        body = {"message": message, "thread_id": str(thread)}
        async with http.stream("POST", "/genie/chat", json=body) as r:
            assert r.status_code == 200, await r.aread()
            assert r.headers["content-type"].startswith("text/event-stream")
            name = ""
            async for line in r.aiter_lines():
                if line.startswith("event:"):
                    name = line.removeprefix("event:").strip()
                elif line.startswith("data:"):
                    events.append((name, json.loads(line.removeprefix("data:").strip())))
    return events


def bearer(token: str) -> dict[str, Any]:
    return {"headers": {"Authorization": f"Bearer {token}"}}


def named(events: list[Event], name: str) -> list[Any]:
    return [d for n, d in events if n == name]


@pytest.fixture
def genie_on(live: LiveServer) -> Iterator[GenieService]:
    svc: GenieService = live.app.state.genie
    yield svc
    svc.configure()  # back to unconfigured, for the next test


def script(svc: GenieService, steps: list[Step], slots: dict[str, Slots]) -> FakeChat:
    fake = FakeChat(steps)
    svc.configure(chat=fake, extractor=ScriptedExtractor(slots), checkpointer=InMemorySaver())
    return fake


TABLE = {REFERENCE: REFERENCE_SLOTS, "yes": YES}


async def test_a_turn_streams_the_trace_cart_and_preview_then_yes_places(
    live: LiveServer, genie_on: GenieService
) -> None:
    picked: dict[str, Any] = {}
    script(
        genie_on,
        [
            call("search_restaurants", spice_min=4, only_matching=True),
            add_cheapest(picked),
            say("Found one."),
        ],
        TABLE,
    )
    token = await new_token(live)
    thread = uuid.uuid4()

    events = await chat(live, REFERENCE, thread, **bearer(token))
    names = [n for n, _ in events]
    assert names[-2:] == ["message", "done"]

    calls, results = named(events, "tool_call"), named(events, "tool_result")
    assert [c["name"] for c in calls] == [r["name"] for r in results]
    assert {c["id"] for c in calls} == {r["id"] for r in results}
    search = next(c for c in calls if c["name"] == "search_restaurants" and c["by"] == "model")
    assert search["args"]["max_price"] == 300  # the limit is added in code
    assert all(r["ok"] for r in results) and all(r["summary"] for r in results)
    assert names.index("tool_call") < names.index("tool_result")

    cart = named(events, "cart")[-1]
    assert cart["items"][0]["dish_id"] == picked["id"]
    [preview] = named(events, "preview")
    assert preview["acks_needed"] == [] and preview["preview"]["total"] <= 300
    [message] = named(events, "message")
    assert message["mode"] == "AWAITING_CONFIRMATION"
    assert preview["preview"]["total_display"] in message["text"]

    events = await chat(live, "yes", thread, **bearer(token))
    [order] = named(events, "order")
    assert order["status"] == "PLACED"
    place = next(c for c in named(events, "tool_call") if c["name"] == "place_order")
    assert place["by"] == "genie"
    assert named(events, "message")[0]["text"].startswith("Order placed")


async def test_refresh_restores_the_thread_and_threads_are_per_user(
    live: LiveServer, genie_on: GenieService
) -> None:
    script(
        genie_on,
        [call("search_restaurants", spice_min=4, only_matching=True), add_cheapest({}), say("Found one.")],
        TABLE,
    )
    alice, bob = await new_token(live), await new_token(live)
    thread = uuid.uuid4()
    await chat(live, REFERENCE, thread, **bearer(alice))

    async with httpx.AsyncClient(base_url=live.base_url, **bearer(alice)) as http:
        r = await http.get(f"/genie/threads/{thread}")
    assert r.status_code == 200
    saved = r.json()
    assert [m["role"] for m in saved["messages"]] == ["user", "genie"]
    assert saved["messages"][0]["text"] == REFERENCE
    assert saved["mode"] == "AWAITING_CONFIRMATION"
    assert saved["preview"]["confirmation_id"] and saved["acks_needed"] == []

    # the same thread id from another user is a different, empty conversation
    async with httpx.AsyncClient(base_url=live.base_url, **bearer(bob)) as http:
        r = await http.get(f"/genie/threads/{thread}")
    assert r.json()["messages"] == [] and r.json()["preview"] is None
    events = await chat(live, "yes", thread, **bearer(bob))
    assert named(events, "order") == []  # bob's "yes" can't confirm alice's summary
    assert "place_order" not in [c["name"] for c in named(events, "tool_call")]


async def test_the_session_cookie_works_and_genie_acts_as_that_user(
    live: LiveServer, genie_on: GenieService
) -> None:
    script(genie_on, [call("get_profile"), say("You're Jain.")], {})
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        r = await http.post(
            "/api/auth/signup",
            json={"email": f"{uuid.uuid4().hex}@example.com", "password": "password123", "diet": "jain"},
        )
        assert r.status_code == 201
        cookies = dict(http.cookies)
    events = await chat(live, "what's my diet?", uuid.uuid4(), cookies=cookies)
    [result] = [r for r in named(events, "tool_result") if r["by"] == "model"]
    assert result["name"] == "get_profile" and result["summary"].startswith("jain")


async def test_a_model_attempt_to_place_is_shown_as_refused(live: LiveServer, genie_on: GenieService) -> None:
    script(genie_on, [call("place_order", confirmation_id="12345"), say("ok")], {})
    events = await chat(live, "just order anything", uuid.uuid4(), **bearer(await new_token(live)))
    [attempt] = [r for r in named(events, "tool_result") if r["name"] == "place_order"]
    assert attempt["outcome"] == "REFUSED" and attempt["by"] == "model" and not attempt["ok"]
    assert attempt["id"] in {c["id"] for c in named(events, "tool_call")}
    assert named(events, "order") == []


async def test_needs_login(live: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        r = await http.post("/genie/chat", json={"message": "hi", "thread_id": str(uuid.uuid4())})
        assert r.status_code == 401
        assert (await http.get(f"/genie/threads/{uuid.uuid4()}")).status_code == 401


async def test_without_a_model_genie_answers_503_and_the_app_still_runs(live: LiveServer) -> None:
    settings = live.app.state.settings.model_copy(
        update={"llm_api_key": "", "llm_api_key_2": "", "groq_api_key": ""}
    )
    svc = GenieService(live.app, settings)
    real = live.app.state.genie
    live.app.state.genie = svc
    try:
        async with httpx.AsyncClient(base_url=live.base_url, **bearer(await new_token(live))) as http:
            r = await http.post("/genie/chat", json={"message": "hi", "thread_id": str(uuid.uuid4())})
            assert r.status_code == 503
            assert (await http.get("/api/profile")).status_code == 200
    finally:
        live.app.state.genie = real


@pytest.fixture
async def spa(tmp_path: Path, settings: Any, clock: Any) -> AsyncIterator[httpx.AsyncClient]:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("no")
    app = create_app(settings, clock, genie=False, web_dist=None)
    mount_spa(app, tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c
    await app.state.engine.dispose()


async def test_the_web_app_is_served_with_a_fallback_to_index(spa: httpx.AsyncClient) -> None:
    assert "id=root" in (await spa.get("/")).text
    assert "id=root" in (await spa.get("/orders/123")).text  # client-side route
    assert (await spa.get("/assets/app.js")).text == "console.log(1)"
    assert "id=root" in (await spa.get("/../secret.txt")).text  # never outside dist
    assert (await spa.get("/api/nope")).status_code == 404  # API paths aren't swallowed
    assert (await spa.get("/health")).json() == {"status": "ok"}
