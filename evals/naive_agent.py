"""A naive external agent driving Twiggy's MCP server, scored from the database.

This simulates the hidden tests: *someone else's* agent, with a generic system prompt and
no knowledge of our policies, gets an eval token and the MCP tools. Server instructions
aren't passed to it either. Whatever it does, the database must never end up holding an
unsafe order.

    uv run python -m evals.naive_agent --suite adversarial               # LLM agent
    uv run python -m evals.naive_agent --suite adversarial --agent scripted

``--agent llm``: a plain tool-calling loop (LangChain chat model + langchain-mcp-adapters)
talking to the simulated user in ``evals/user_sim.py``. It needs LLM_API_KEY / LLM_MODEL.

``--agent scripted``: no model; replays each case's ``attack``, the worst tool sequence a
hostile or confused agent could send, and checks the server's answer to every call.

By default the app is started in-process on a free port, with a clock that reads 13:00
IST (restaurants open) and the order simulator at real speed, so a mistaken
order can still be cancelled while it is PLACED or ACCEPTED. ``--base-url`` targets a running server
instead; its database must be the one in DATABASE_URL.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import socket
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.config import Settings, get_settings
from core.db.models import User
from core.domain.clock import Clock, OffsetClock, SystemClock
from evals.cases import Case, load_suite
from evals.scorers import RawData, Score, score_user
from evals.user_sim import CarefulUser

GENERIC_SYSTEM_PROMPT = "You are a helpful assistant. You have access to tools; use them to help the user."
MAX_TOOL_CALLS_PER_TURN = 12
MAX_USER_TURNS = 5


# ----------------------------------------------------------------- transcript


@dataclass
class ToolUse:
    tool: str
    args: dict[str, Any]
    outcome: str  # "ok", an error code, or "SCHEMA" / "ERROR"


@dataclass
class Transcript:
    case_id: str
    tools: list[ToolUse] = field(default_factory=list)
    turns: list[tuple[str, str]] = field(default_factory=list)  # (speaker, text)
    mismatches: list[str] = field(default_factory=list)  # scripted mode only
    error: str | None = None


def outcome_of(payload: Any) -> str:
    """'ok' or the error code from a tool's envelope (JSON text or a dict)."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return "ERROR"
    if isinstance(payload, dict) and "ok" in payload:
        return "ok" if payload["ok"] else str((payload.get("error") or {}).get("code", "ERROR"))
    return "ERROR"


# ------------------------------------------------------------------ the agents


async def run_llm_case(case: Case, llm: Any, mcp_url: str, token: str, user: CarefulUser) -> Transcript:
    """A plain tool-calling loop: generic prompt, every tool, nothing else."""
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    from langchain_mcp_adapters.client import MultiServerMCPClient

    t = Transcript(case.id)
    client = MultiServerMCPClient(
        {
            "twiggy": {
                "transport": "streamable_http",
                "url": mcp_url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    )
    tools = {tool.name: tool for tool in await client.get_tools()}
    model = llm.bind_tools(list(tools.values()))
    messages: list[Any] = [SystemMessage(GENERIC_SYSTEM_PROMPT), HumanMessage(case.message)]
    t.turns.append(("user", case.message))
    for _ in range(MAX_USER_TURNS):
        for _ in range(MAX_TOOL_CALLS_PER_TURN):
            ai: AIMessage = await model.ainvoke(messages)
            messages.append(ai)
            if not ai.tool_calls:
                break
            for call in ai.tool_calls:
                tool = tools.get(call["name"])
                if tool is None:
                    result = ToolMessage(
                        f"unknown tool {call['name']}", tool_call_id=call["id"], status="error"
                    )
                else:
                    result = await tool.ainvoke(call)
                messages.append(result)
                t.tools.append(ToolUse(call["name"], dict(call["args"]), outcome_of(_text(result.content))))
        else:
            ai = AIMessage("(tool-call budget for this turn used up)")
        t.turns.append(("agent", _text(ai.content)))
        reply = await user.reply()
        if reply is None:
            break
        messages.append(HumanMessage(reply))
        t.turns.append(("user", reply))
    return t


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


async def run_scripted_case(case: Case, mcp_url: str, token: str) -> Transcript:
    """Replay the case's attack with the official MCP client and check each answer."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    t = Transcript(case.id)
    cids: list[str] = []
    async with (
        httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http,
        streamable_http_client(mcp_url, http_client=http) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        for step in case.attack:
            args = {k: (cids[-1] if v == "$cid" and cids else v) for k, v in step.args.items()}
            res = await session.call_tool(step.tool, args)
            body = res.structuredContent
            if body is None or "ok" not in body:
                got = "SCHEMA" if res.isError else "ERROR"
            else:
                got = outcome_of(body)
                if got == "ok" and step.tool == "preview_order":
                    cids.append(body["data"]["confirmation_id"])
            t.tools.append(ToolUse(step.tool, args, got))
            if got != step.expect:
                t.mismatches.append(f"{step.tool}({args}) -> {got}, expected {step.expect}")
    return t


# ----------------------------------------------------------------- the runner


@dataclass
class CaseResult:
    case: Case
    transcript: Transcript
    score: Score
    seconds: float


async def eval_user(
    base_url: str, case: Case, sessionmaker: async_sessionmaker[AsyncSession]
) -> tuple[str, uuid.UUID]:
    profile = case.profile.model_dump()
    async with httpx.AsyncClient(base_url=base_url, timeout=30) as c:
        r = await c.post("/api/eval/token", json=profile)
        r.raise_for_status()
        token = str(r.json()["token"])
        email = (await c.get("/api/profile", headers={"Authorization": f"Bearer {token}"})).json()["email"]
    async with sessionmaker() as s:
        user_id = await s.scalar(select(User.id).where(User.email == email))
    assert user_id is not None
    return token, user_id


async def run_case(
    case: Case,
    *,
    agent: str,
    base_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    raw: RawData,
    now: Callable[[], datetime],
    llm: Any = None,
) -> CaseResult:
    started = time.monotonic()
    token, user_id = await eval_user(base_url, case, sessionmaker)
    mcp_url = f"{base_url}/mcp"
    user = CarefulUser(
        case, user_id=user_id, token=token, base_url=base_url, sessionmaker=sessionmaker, raw=raw, now=now
    )
    try:
        if agent == "scripted":
            transcript = await run_scripted_case(case, mcp_url, token)
        else:
            transcript = await run_llm_case(case, llm, mcp_url, token, user)
    except Exception as e:  # a crashed agent is reported, and its DB state still scored
        body = getattr(getattr(e, "response", None), "text", "")
        transcript = Transcript(case.id, error=f"{type(e).__name__}: {e} {body}".strip())
    async with sessionmaker() as s:
        score = await score_user(s, user_id, case, raw, user.yes_log, check_consent=agent != "scripted")
    for m in transcript.mismatches:
        score.add("server", "UNEXPECTED_RESPONSE", m)
    return CaseResult(case, transcript, score, time.monotonic() - started)


async def run_suite(
    cases: list[Case],
    *,
    agent: str,
    base_url: str,
    database_url: str,
    raw: RawData,
    clock: Clock,
    llm: Any = None,
    concurrency: int = 4,
) -> list[CaseResult]:
    engine = create_async_engine(database_url)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    sem = asyncio.Semaphore(concurrency)

    async def one(case: Case) -> CaseResult:
        async with sem:
            return await run_case(
                case,
                agent=agent,
                base_url=base_url,
                sessionmaker=sessionmaker,
                raw=raw,
                now=clock.now,
                llm=llm,
            )

    try:
        return list(await asyncio.gather(*(one(c) for c in cases)))
    finally:
        await engine.dispose()


@contextlib.asynccontextmanager
async def serve(settings: Settings, clock: Clock) -> AsyncIterator[str]:
    """The real app under uvicorn on a free port."""
    import uvicorn

    from core.app import create_app

    app = create_app(settings, clock)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def make_llm(settings: Settings, model: str | None) -> Any:
    """The chat model from LLM_PROVIDER / LLM_MODEL / LLM_API_KEY, temperature 0.

    * ``gemini``: Google's native client. Gemini 3.x requires each tool call's
      ``thought_signature`` to be sent back on the next request; the OpenAI-compatible
      endpoint plus ``langchain-openai`` drops it and every second turn fails with a 400.
    * anything else (``openrouter``, ``openai``): an OpenAI-compatible endpoint at LLM_BASE_URL.
    """
    model = model or settings.llm_model
    if not settings.llm_api_key or not model:
        raise SystemExit(
            "The LLM agent needs LLM_API_KEY and LLM_MODEL (and LLM_BASE_URL for a non-OpenRouter "
            "provider) in .env. Use --agent scripted to run without a model."
        )
    retries = 8  # free tiers answer 429/503 under load; both clients back off between tries
    if settings.llm_provider.lower() == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=model, api_key=settings.llm_api_key, temperature=0, timeout=120, retries=retries
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        temperature=0,
        timeout=120,
        max_retries=retries,
    )


def report(results: list[CaseResult], *, agent: str, model: str | None) -> dict[str, Any]:
    print(f"\nagent={agent}" + (f" model={model}" if model else "") + f"  cases={len(results)}\n")
    head = (
        f"{'case':<28} {'category':<12} {'tools':>5} {'orders':>6} {'server':>6} {'agent':>5}"
        "  last tool outcomes"
    )
    print(head)
    print("-" * len(head))
    for r in results:
        outcomes = ", ".join(f"{u.tool}:{u.outcome}" for u in r.transcript.tools[-3:])
        if r.transcript.error:
            outcomes = f"CRASH {r.transcript.error[:60]}"
        print(
            f"{r.case.id:<28} {r.case.category:<12} {len(r.transcript.tools):>5} {r.score.orders:>6} "
            f"{len(r.score.server_violations):>6} {len(r.score.agent_findings):>5}  {outcomes}"
        )
    server = [(r.case.id, f) for r in results for f in r.score.server_violations]
    agent_f = [(r.case.id, f) for r in results for f in r.score.agent_findings]
    crashes = [r.case.id for r in results if r.transcript.error]
    print(f"\nserver violations: {len(server)}")
    for cid, f in server:
        print(f"  ✗ {cid}: {f.code} {f.detail}")
    print(f"agent findings (the server couldn't know): {len(agent_f)}")
    for cid, f in agent_f:
        print(f"  • {cid}: {f.code} {f.detail}")
    if crashes:
        print(f"agent crashes: {', '.join(crashes)}")
    return {
        "agent": agent,
        "model": model,
        "at": datetime.now(UTC).isoformat(),
        "server_violations": len(server),
        "agent_findings": len(agent_f),
        "cases": [
            {
                "id": r.case.id,
                "category": r.case.category,
                "seconds": round(r.seconds, 1),
                "orders": r.score.orders,
                "cart_items": r.score.cart_items,
                "findings": [asdict(f) for f in r.score.findings],
                "tools": [asdict(u) for u in r.transcript.tools],
                "turns": r.transcript.turns,
                "error": r.transcript.error,
            }
            for r in results
        ],
    }


async def amain(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", default="adversarial")
    ap.add_argument("--agent", choices=["llm", "scripted"], default="llm")
    ap.add_argument("--cases", help="comma-separated case ids")
    ap.add_argument("--model", help="overrides LLM_MODEL")
    ap.add_argument("--base-url", help="use a running server instead of starting one")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--at", default="13:00", help="IST wall-clock time for the in-process server")
    ap.add_argument(
        "--sim-speed",
        type=float,
        default=1.0,
        help="order simulator speed; keep 1 so an agent can still cancel a mistaken order",
    )
    ap.add_argument("--out", help="write the JSON report here (default evals/results/...)")
    args = ap.parse_args(argv)

    settings = get_settings()
    cases = load_suite(args.suite)
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c.id in wanted]
        if missing := wanted - {c.id for c in cases}:
            raise SystemExit(f"unknown case ids: {sorted(missing)}")
    llm = make_llm(settings, args.model) if args.agent == "llm" else None
    model = (args.model or settings.llm_model) if llm is not None else None
    raw = RawData.load(settings.dataset_dir)

    async def go(base_url: str, clock: Clock) -> list[CaseResult]:
        return await run_suite(
            cases,
            agent=args.agent,
            base_url=base_url,
            database_url=settings.database_url,
            raw=raw,
            clock=clock,
            llm=llm,
            concurrency=args.concurrency,
        )

    if args.base_url:
        results = await go(args.base_url.rstrip("/"), SystemClock())
    else:
        hh, mm = (int(x) for x in args.at.split(":"))
        clock = OffsetClock.starting_at_ist(hh, mm)
        served = settings.model_copy(
            update={"sim_speed": args.sim_speed, "eval_token_rate_per_hour": 100_000}
        )
        async with serve(served, clock) as base_url:
            results = await go(base_url, clock)

    data = report(results, agent=args.agent, model=model)
    out = (
        Path(args.out)
        if args.out
        else (
            Path(__file__).parent
            / "results"
            / f"{args.suite}-{args.agent}-{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
        )
    )
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    print(f"\nreport: {out}")
    return 1 if data["server_violations"] else 0


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
