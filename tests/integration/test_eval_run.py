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
