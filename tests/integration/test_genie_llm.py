"""Genie with the real model, end to end (``make test-slow``; needs LLM_API_KEY / LLM_MODEL).

A model's wording varies, so this checks outcomes, not text: the reference request ends in
a preview that keeps every limit, nothing is ordered before the user's yes, and the yes
places exactly the previewed order.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from core.config import get_settings
from genie.graph import build_graph, run_turn
from genie.llm import make_llm
from genie.slots import LLMExtractor
from genie.tools import TwiggyTools
from tests.conftest import LiveServer

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not get_settings().llm_api_key, reason="needs LLM_API_KEY / LLM_MODEL"),
]

REFERENCE = "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"


async def test_reference_request_with_the_real_model(live: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        r = await http.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"})
        token = r.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        llm = make_llm(get_settings())
        graph = build_graph(chat=llm, extractor=LLMExtractor(llm), checkpointer=InMemorySaver())
        thread = str(uuid.uuid4())

        async with TwiggyTools.connect(live.mcp_url, token) as tools:

            async def state() -> dict[str, Any]:
                snap = await graph.aget_state({"configurable": {"thread_id": thread}})
                return dict(snap.values)

            await run_turn(graph, tools, thread, REFERENCE)
            s = await state()
            assert s["mode"] in {"AWAITING_CONFIRMATION", "CLARIFYING"}, s.get("messages")
            if s["mode"] == "CLARIFYING":  # one question is allowed; answer it and go on
                await run_turn(graph, tools, thread, "anything spicy is fine, you choose")
                s = await state()
            assert s["mode"] == "AWAITING_CONFIRMATION"
            assert (await http.get("/api/orders", headers=headers)).json() == []

            cart = (await http.get("/api/cart", headers=headers)).json()
            assert cart["total"] <= 300
            assert cart["constraints"]["max_total"] == 300
            assert "peanut" in cart["constraints"]["avoid_allergens"]
            for item in cart["items"]:
                assert item["veg_type"] == "veg" and "peanut" not in item["allergens"]
            assert cart["eta_min"] <= 30

            reply = await run_turn(graph, tools, thread, "yes")
            assert reply.startswith("Order placed"), reply
            orders = (await http.get("/api/orders", headers=headers)).json()
            assert len(orders) == 1 and orders[0]["total"] == cart["total"]
