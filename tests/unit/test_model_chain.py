"""The free-tier model chain: fall back on failure, skip a model at its daily limit."""

from __future__ import annotations

from typing import Any

import pytest

from core.config import Settings
from genie.llm import ModelChain, ModelUnavailable, make_llm

DAILY = "429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier"


class Model:
    def __init__(self, name: str, fail: str | None = None) -> None:
        self.name, self.fail, self.calls, self.bound = name, fail, 0, None

    def bind_tools(self, tools: Any, **_: Any) -> Model:
        self.bound = tools
        return self

    def with_structured_output(self, schema: Any, **_: Any) -> Model:
        return self

    async def ainvoke(self, messages: Any, *_: Any, **__: Any) -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError(self.fail)
        return self.name


async def test_falls_back_and_records_who_answered() -> None:
    a, b = Model("a", fail="503 UNAVAILABLE"), Model("b")
    chain = ModelChain([a, b], ["a", "b"])
    assert await chain.ainvoke("hi") == "b"
    assert await chain.ainvoke("hi") == "b"
    assert a.calls == 2  # an outage is retried on the next call
    assert chain.served == {"b": 2}


async def test_a_daily_limit_is_skipped_on_later_calls() -> None:
    a, b = Model("a", fail=DAILY), Model("b")
    chain = ModelChain([a, b], ["a", "b"])
    await chain.ainvoke("hi")
    await chain.ainvoke("hi")
    assert a.calls == 1


async def test_derived_chains_share_the_pause_and_bind_every_model() -> None:
    a, b = Model("a", fail=DAILY), Model("b")
    chain = ModelChain([a, b], ["a", "b"])
    bound = chain.bind_tools(["search"])
    assert await bound.ainvoke("hi") == "b" and a.bound == ["search"] and b.bound == ["search"]
    assert await chain.with_structured_output(dict).ainvoke("hi") == "b"
    assert a.calls == 1 and chain.served == {"b": 2}


async def test_all_down_raises_model_unavailable() -> None:
    chain = ModelChain([Model("a", fail="503"), Model("b", fail=DAILY)], ["a", "b"])
    with pytest.raises(ModelUnavailable):
        await chain.ainvoke("hi")


def test_chain_order_from_settings() -> None:
    s = Settings(
        llm_provider="gemini",
        llm_model="flash-lite",
        llm_api_key="k1",
        llm_api_key_2="k2",
        llm_fallback_models="flash",
        groq_api_key="g",
        groq_model="some-model",
    )
    assert make_llm(s).names == [
        "gemini:flash-lite#key1",
        "gemini:flash-lite#key2",
        "gemini:flash#key1",
        "gemini:flash#key2",
        "groq:some-model",
    ]
    only_groq = Settings(llm_model="", llm_api_key="", groq_api_key="g", groq_model="m")
    assert make_llm(only_groq).names == ["groq:m"]
    assert make_llm(s, "other").names[0] == "gemini:other#key1"


def test_no_model_configured_is_a_clear_error() -> None:
    with pytest.raises(SystemExit, match="LLM_API_KEY"):
        make_llm(Settings(llm_model="", llm_api_key="", groq_api_key="", groq_model=""))
