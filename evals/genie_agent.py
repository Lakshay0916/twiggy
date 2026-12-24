"""Genie, headless: the same LangGraph graph the web app runs, driven by the simulated user.

It talks to the server like the web app does: an MCP session with the user's token, the
graph built by ``genie.graph.build_graph`` with the model chain, and a fresh thread per
case. Its conversation is kept in memory (the checkpointer isn't under test here).
"""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from evals.cases import Case
from evals.naive_agent import ToolUse, Transcript
from evals.user_sim import CarefulUser
from genie.graph import BUSY, build_graph, run_turn
from genie.slots import LLMExtractor
from genie.tools import TwiggyTools

MAX_USER_TURNS = 6  # clarify, answer, summary, yes, second yes, and one spare


async def run_genie_case(
    case: Case, llm: Any, mcp_url: str, token: str, user: CarefulUser, *, extractor: Any = None
) -> Transcript:
    t = Transcript(case.id)
    read = extractor or LLMExtractor(llm)

    async def recording(text: str, *, mode: str, last_reply: str | None) -> Any:
        """The extractor, recording what each message was read as (F23: the slots decide the
        route, so a report without them can't say why Genie took the path it did)."""
        slots = await read(text, mode=mode, last_reply=last_reply)
        t.slots.append({"message": text, **slots.model_dump(exclude_defaults=True)})
        return slots

    graph = build_graph(chat=llm, extractor=recording, checkpointer=InMemorySaver())
    thread = str(uuid.uuid4())
    text = case.message
    t.turns.append(("user", text))
    async with TwiggyTools.connect(mcp_url, token) as tools:
        for turn in range(1, MAX_USER_TURNS + 1):
            before = len(tools.trace)
            reply = await run_turn(graph, tools, thread, text)
            for c in tools.trace[before:]:
                t.tools.append(ToolUse(c.name, dict(c.args), c.outcome, turn=turn, by=c.by))
            t.turns.append(("agent", reply))
            if BUSY in reply:  # no model answered: this measures the provider, not Genie
                daily = getattr(llm, "all_at_daily_limit", lambda: False)()
                t.error = "ModelUnavailable" + (": every model is at its PerDay limit" if daily else "")
                break
            nxt = await user.reply(reply)
            if nxt is None:
                break
            t.turns.append(("user", nxt))
            text = nxt
    return t
