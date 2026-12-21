"""Talk to Genie in the terminal.

    uv run python -m genie.cli --diet veg --allergens peanut --city Bengaluru --at 13:00
    uv run python -m genie.cli --say "order something spicy under ₹300" --say "yes"

By default the app is started in-process (``--at`` sets the IST wall clock, so restaurants
are open whenever you run it) and a fresh eval user is created with the given profile.
``--base-url`` / ``--token`` use a running server and an existing token instead.
Conversations are kept in Postgres (``--thread`` resumes one); ``--memory`` keeps them in memory.
Each tool call is printed under Genie's reply.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from core.config import get_settings
from core.devserver import serve
from core.domain.clock import Clock, OffsetClock, SystemClock
from genie.checkpoint import postgres_checkpointer
from genie.graph import build_graph, run_turn
from genie.llm import make_llm
from genie.slots import LLMExtractor
from genie.tools import ToolCall, TwiggyTools

DIM, BOLD, RESET = "\033[2m", "\033[1m", "\033[0m"


def show_call(c: ToolCall) -> None:
    args = json.dumps(c.args, ensure_ascii=False, separators=(", ", "="))[1:-1].replace('"', "")
    who = "" if c.by == "model" else " (genie)"
    print(f"{DIM}   ⚙ {c.name}({args}) → {c.outcome} · {c.ms} ms{who}{RESET}")


async def eval_token(base_url: str, args: argparse.Namespace) -> str:
    body: dict[str, Any] = {"diet": args.diet, "allergens": args.allergens or [], "city": args.city}
    if args.budget:
        body["budget"] = args.budget
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.post(f"{base_url}/api/eval/token", json=body)
        r.raise_for_status()
        return str(r.json()["token"])


@contextlib.asynccontextmanager
async def app_url(args: argparse.Namespace) -> AsyncIterator[str]:
    if args.base_url:
        yield args.base_url.rstrip("/")
        return
    settings = get_settings()
    clock: Clock = SystemClock()
    if args.at:
        hh, mm = (int(x) for x in args.at.split(":"))
        clock = OffsetClock.starting_at_ist(hh, mm)
    served = settings.model_copy(update={"sim_speed": args.sim_speed})
    async with serve(served, clock) as url:
        yield url


@contextlib.asynccontextmanager
async def checkpointer(memory: bool) -> AsyncIterator[Any]:
    if memory:
        from langgraph.checkpoint.memory import InMemorySaver

        yield InMemorySaver()
        return
    async with postgres_checkpointer(get_settings().database_url) as saver:
        yield saver


async def amain(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", help="a running Twiggy server (default: start one in-process)")
    ap.add_argument("--token", help="an existing bearer token (default: a fresh eval user)")
    ap.add_argument("--diet", default="veg")
    ap.add_argument("--allergens", nargs="*", default=[])
    ap.add_argument("--city", default="Bengaluru")
    ap.add_argument("--budget", type=float)
    ap.add_argument("--at", help="IST wall-clock time for the in-process server, e.g. 13:00")
    ap.add_argument("--sim-speed", type=float, default=1.0)
    ap.add_argument("--thread", help="resume a conversation")
    ap.add_argument("--memory", action="store_true", help="keep the conversation in memory only")
    ap.add_argument("--model", help="overrides LLM_MODEL")
    ap.add_argument("--say", action="append", help="send these messages in order, then exit")
    args = ap.parse_args(argv)

    settings = get_settings()
    llm = make_llm(settings, args.model)
    thread = args.thread or str(uuid.uuid4())
    async with app_url(args) as base_url, checkpointer(args.memory) as saver:
        token = args.token or await eval_token(base_url, args)
        graph = build_graph(chat=llm, extractor=LLMExtractor(llm), checkpointer=saver)
        async with TwiggyTools.connect(f"{base_url}/mcp", token) as tools:
            tools.on_call = show_call
            profile = (await tools.call("get_profile", {}))["data"]
            print(
                f"{DIM}Genie · models {', '.join(llm.names)} · thread {thread}\n"
                f"profile: {profile['diet']}, allergens {profile['allergens'] or 'none'}, "
                f"budget {profile['default_budget'] or 'none'}, {profile['address']['city']}{RESET}\n"
            )
            scripted = list(args.say or [])
            while True:
                if args.say is not None:
                    if not scripted:
                        break
                    text = scripted.pop(0)
                    print(f"{BOLD}you>{RESET} {text}")
                else:
                    try:
                        text = await asyncio.to_thread(input, f"{BOLD}you>{RESET} ")
                    except EOFError:
                        break
                    if text.strip() in {"/quit", "/exit"}:
                        break
                    if not text.strip():
                        continue
                before = dict(llm.served)
                reply = await run_turn(graph, tools, thread, text)
                used = {m: n - before.get(m, 0) for m, n in llm.served.items() if n > before.get(m, 0)}
                print(f"{BOLD}genie>{RESET} {reply}")
                calls = ", ".join(f"{m} ×{n}" for m, n in used.items()) or "none"
                print(f"{DIM}   (model calls: {calls}){RESET}\n")
    return 0


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
