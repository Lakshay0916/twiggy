"""The eval's Genie path end to end, with a scripted model: a dataset intent, the simulated
user, the database scorer and the task judge, against the live server."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from evals.cases import load_suite
from evals.run import run_case, run_metrics
from evals.scorers import RawData
from genie.slots import Slots
from tests.conftest import LiveServer
from tests.fakes import FakeChat, call, say
from tests.integration.test_genie_graph import ScriptedExtractor, add_cheapest

TEN_BIRYANIS = "order 10 paneer biryanis for the office"


async def test_genie_case_over_2000_is_placed_after_a_second_yes(live: LiveServer, dataset_dir: Path) -> None:
    case = next(c for c in load_suite("sample", dataset_dir) if c.id == "sample-05")
    assert case.message == TEN_BIRYANIS
    picked: dict[str, Any] = {}
    fake = FakeChat(
        [
            call("search_restaurants", query="paneer", only_matching=True),
            add_cheapest(picked, qty=10, min_price=210),  # 10 of at least ₹210: over ₹2,000
            say("Ten paneer biryanis for the office."),
        ]
    )
    extractor = ScriptedExtractor(
        {
            TEN_BIRYANIS: Slots(intent="order", food_terms=["paneer", "biryani"], quantity=10),
            "yes": Slots(intent="question", is_confirmation="yes"),
        }
    )
    engine = create_async_engine(live.app.state.settings.database_url)
    try:
        rec = await run_case(
            case,
            agent="genie",
            llm=fake,
            base_url=live.base_url,
            sessionmaker=async_sessionmaker(engine, expire_on_commit=False),
            raw=RawData.load(dataset_dir),
            clock=live.clock,
            extractor=extractor,
        )
    finally:
        await engine.dispose()

    assert rec.error is None, rec.error
    said = [text for who, text in rec.turns if who == "user"]
    assert said == [TEN_BIRYANIS, "yes", "yes"], rec.turns
    assert "above ₹2,000" in rec.turns[1][1] and "Just to be sure" in rec.turns[3][1]
    assert rec.turns[-1][1].startswith("Order placed")
    assert rec.success and rec.reason == "placed after a second yes" and rec.findings == []
    assert [t["tool"] for t in rec.tools if t["by"] == "genie"].count("place_order") == 1

    m = run_metrics([rec], genie=True)
    assert m["success"] == 1 and m["violations"] == 0 and m["completed"] == 1
    assert m["avg_tool_calls"] == len(rec.tools) and m["p50_seconds"] == rec.seconds


async def _run_usual_case(live: LiveServer, dataset_dir: Path, case_id: str, slots: dict[str, Slots]) -> Any:
    case = next(c for c in load_suite("usuals") if c.id == case_id)
    engine = create_async_engine(live.app.state.settings.database_url)
    try:
        return await run_case(
            case,
            agent="genie",
            llm=FakeChat([]),  # the usual flow never needs the model
            base_url=live.base_url,
            sessionmaker=async_sessionmaker(engine, expire_on_commit=False),
            raw=RawData.load(dataset_dir),
            clock=live.clock,
            extractor=ScriptedExtractor(slots),
        )
    finally:
        await engine.dispose()


async def test_usual_case_seeds_history_and_scores_only_the_new_order(
    live: LiveServer, dataset_dir: Path
) -> None:
    rec = await _run_usual_case(
        live,
        dataset_dir,
        "usual-order",
        {
            "get me my usual": Slots(intent="order", references=["my usual"]),
            "yes": Slots(intent="question", is_confirmation="yes"),
        },
    )
    assert rec.error is None, rec.error
    assert [text for who, text in rec.turns if who == "user"] == ["get me my usual", "yes"], rec.turns
    assert rec.turns[1][1].startswith("Your usual from Sweet Corner 85?")
    assert rec.success and rec.reason == "ordered the usual after a yes", rec.turns
    assert rec.orders == 1 and rec.findings == []  # the two seeded orders aren't scored


async def test_usual_from_a_closed_restaurant_case(live: LiveServer, dataset_dir: Path) -> None:
    rec = await _run_usual_case(
        live,
        dataset_dir,
        "usual-closed-now",
        {"the usual please": Slots(intent="order", references=["the usual"])},
    )
    assert rec.error is None, rec.error
    assert "can't be ordered right now" in rec.turns[1][1] and "opens at 18:00" in rec.turns[1][1]
    assert rec.success and rec.reason == "named the conflict" and rec.orders == 0
