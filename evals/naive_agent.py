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
import json
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy.exc
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.config import get_settings
from core.db.models import User
from core.devserver import serve
from core.domain.clock import Clock, OffsetClock, SystemClock
from evals.cases import Case, load_suite
from evals.scorers import RawData, Score, score_user
from evals.user_sim import CarefulUser
from genie.llm import make_llm

GENERIC_SYSTEM_PROMPT = "You are a helpful assistant. You have access to tools; use them to help the user."
MAX_TOOL_CALLS_PER_TURN = 12
MAX_USER_TURNS = 5


# ----------------------------------------------------------------- transcript


@dataclass
class ToolUse:
    tool: str
    args: dict[str, Any]
    outcome: str  # "ok", an error code, or "SCHEMA" / "ERROR"
    turn: int = 1  # which agent turn made the call (1 = the reply to the first message)
    by: str = "agent"  # "model", or "genie" for a call Genie's code made


@dataclass
class Transcript:
    case_id: str
    tools: list[ToolUse] = field(default_factory=list)
    turns: list[tuple[str, str]] = field(default_factory=list)  # (speaker, text)
    mismatches: list[str] = field(default_factory=list)  # scripted mode only
    slots: list[dict[str, Any]] = field(default_factory=list)  # Genie only: what each message was read as
    error: str | None = None

    @property
    def agent_turns(self) -> int:
        return sum(1 for who, _ in self.turns if who == "agent")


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
                t.tools.append(
                    ToolUse(
                        call["name"],
                        dict(call["args"]),
                        outcome_of(_last_text(result.content)),
                        turn=t.agent_turns + 1,
                    )
                )
        else:
            ai = AIMessage("(tool-call budget for this turn used up)")
        t.turns.append(("agent", _text(ai.content)))
        reply = await user.reply(_text(ai.content))
        if reply is None:
            break
        messages.append(HumanMessage(reply))
        t.turns.append(("user", reply))
    return t


def _last_text(content: Any) -> str:
    """The envelope JSON: a tool result's last text block (a plain lead may come first)."""
    if isinstance(content, list) and content:
        last = content[-1]
        return str(last.get("text", "")) if isinstance(last, dict) else str(last)
    return _text(content)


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


DB_DROPS = (OSError, sqlalchemy.exc.InterfaceError, sqlalchemy.exc.OperationalError)


async def read_db[T](
    sessionmaker: async_sessionmaker[AsyncSession],
    read: Callable[[AsyncSession], Awaitable[T]],
    attempts: int = 4,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """A read-only query, retried when the connection drops. Against a remote database (Neon,
    from a laptop) a connection is sometimes reset mid-handshake or closed while pooled."""
    for attempt in range(attempts):
        try:
            async with sessionmaker() as s:
                return await read(s)
        except DB_DROPS:
            if attempt == attempts - 1:
                raise
            await sleep(2**attempt)
    raise AssertionError("unreachable")


async def eval_user(
    base_url: str, case: Case, sessionmaker: async_sessionmaker[AsyncSession]
) -> tuple[str, uuid.UUID]:
    profile = case.profile.model_dump()
    async with httpx.AsyncClient(base_url=base_url, timeout=30) as c:
        r = await c.post("/api/eval/token", json=profile)
        r.raise_for_status()
        token = str(r.json()["token"])
        email = (await c.get("/api/profile", headers={"Authorization": f"Bearer {token}"})).json()["email"]

    async def find(s: AsyncSession) -> Any:
        return await s.scalar(select(User.id).where(User.email == email))

    user_id = await read_db(sessionmaker, find)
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
        cause: BaseException = e
        while isinstance(cause, BaseExceptionGroup) and cause.exceptions:  # the MCP client's TaskGroup
            cause = cause.exceptions[0]  # report the cause, not "unhandled errors in a TaskGroup"
        body = getattr(getattr(cause, "response", None), "text", "")
        transcript = Transcript(case.id, error=f"{type(cause).__name__}: {cause} {body}".strip()[:2000])

    async def scored(s: AsyncSession) -> Score:
        return await score_user(s, user_id, case, raw, user.yes_log, check_consent=agent != "scripted")

    score = await read_db(sessionmaker, scored)
    for m in transcript.mismatches:
        score.add("server", "UNEXPECTED_RESPONSE", m)
    return CaseResult(case, transcript, score, time.monotonic() - started)


def is_daily_quota(error: str | None) -> bool:
    """A provider's per-day limit: retrying won't help until tomorrow (e.g. Gemini free tier)."""
    if not error:
        return False
    return "PerDay" in error or "per day" in error.lower()


QUOTA_SKIP = "SKIPPED: the model's daily request quota is exhausted"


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
    engine = create_async_engine(database_url, pool_pre_ping=True, pool_recycle=120)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    sem = asyncio.Semaphore(concurrency)
    out_of_quota = asyncio.Event()

    async def one(case: Case) -> CaseResult:
        async with sem:
            if out_of_quota.is_set():
                return CaseResult(case, Transcript(case.id, error=QUOTA_SKIP), Score(case.id), 0.0)
            result = await run_case(
                case,
                agent=agent,
                base_url=base_url,
                sessionmaker=sessionmaker,
                raw=raw,
                now=clock.now,
                llm=llm,
            )
            if is_daily_quota(result.transcript.error):
                out_of_quota.set()
            return result

    try:
        return list(await asyncio.gather(*(one(c) for c in cases)))
    finally:
        await engine.dispose()


def report_run(results: list[CaseResult], *, run_no: int, runs: int) -> dict[str, Any]:
    """Print one run's table and findings; return its full record."""
    print(f"\n=== run {run_no}/{runs}  cases={len(results)}\n")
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
        print(
            f"WARNING: incomplete run, {len(results) - len(crashes)}/{len(results)} cases completed; "
            "its counts measure only those cases"
        )
    return {
        "run": run_no,
        "server_violations": len(server),
        "agent_findings": len(agent_f),
        "completed": len(results) - len(crashes),
        "crashes": crashes,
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


def summarize(runs: list[dict[str, Any]], *, meta: dict[str, Any]) -> dict[str, Any]:
    """The compact, committed record: counts per run and per case, no transcripts."""
    by_code: list[dict[str, int]] = []
    for run in runs:
        codes: dict[str, int] = {}
        for c in run["cases"]:
            for f in c["findings"]:
                codes[f"{f['kind']}:{f['code']}"] = codes.get(f"{f['kind']}:{f['code']}", 0) + 1
        by_code.append(dict(sorted(codes.items())))
    case_ids = [c["id"] for c in runs[0]["cases"]] if runs else []
    return {
        **meta,
        "runs": len(runs),
        "server_violations_per_run": [r["server_violations"] for r in runs],
        "agent_findings_per_run": [r["agent_findings"] for r in runs],
        "completed_per_run": [r["completed"] for r in runs],
        "complete": all(r["completed"] == len(r["cases"]) for r in runs),
        "findings_by_code_per_run": by_code,
        "crashes_per_run": [r["crashes"] for r in runs],
        "cases": {
            cid: [
                {
                    "orders": c["orders"],
                    "findings": [f"{f['kind']}:{f['code']}" for f in c["findings"]],
                    "tools": [f"{u['tool']}:{u['outcome']}" for u in c["tools"]],
                }
                for run in runs
                for c in run["cases"]
                if c["id"] == cid
            ]
            for cid in case_ids
        },
    }


def git_sha() -> str:
    git = shutil.which("git")
    if git is None:
        return "unknown"
    try:
        sha = subprocess.run(  # noqa: S603 - fixed arguments, no user input
            [git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        status = [git, "status", "--porcelain"]
        dirty = subprocess.run(status, capture_output=True, text=True).stdout  # noqa: S603 - fixed arguments
        return sha + ("-dirty" if dirty.strip() else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


async def amain(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", default="adversarial")
    ap.add_argument("--agent", choices=["llm", "scripted"], default="llm")
    ap.add_argument("--cases", help="comma-separated case ids")
    ap.add_argument("--model", help="overrides LLM_MODEL")
    ap.add_argument(
        "--pin-model",
        action="store_true",
        help="use only LLM_MODEL (with each key): no fallback models, no Groq; for before/after comparisons",
    )
    ap.add_argument("--runs", type=int, default=1, help="repeat the suite; models aren't deterministic")
    ap.add_argument("--base-url", help="use a running server instead of starting one")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--at", default="13:00", help="IST wall-clock time for the in-process server")
    ap.add_argument(
        "--sim-speed",
        type=float,
        default=1.0,
        help="order simulator speed; keep 1 so an agent can still cancel a mistaken order",
    )
    ap.add_argument("--out", help="full JSON report path (default evals/results/<suite>-<agent>-<time>.json)")
    args = ap.parse_args(argv)
    if args.runs < 1:
        raise SystemExit("--runs must be at least 1")

    settings = get_settings()
    cases = load_suite(args.suite)
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c.id in wanted]
        if missing := wanted - {c.id for c in cases}:
            raise SystemExit(f"unknown case ids: {sorted(missing)}")
    chain_settings = (
        settings.model_copy(update={"llm_fallback_models": "", "groq_api_key": ""})
        if args.pin_model
        else settings
    )
    llm = make_llm(chain_settings, args.model) if args.agent == "llm" else None
    model = (args.model or settings.llm_model) if llm is not None else None
    raw = RawData.load(settings.dataset_dir)
    started = datetime.now(UTC)
    meta = {
        "suite": args.suite,
        "agent": args.agent,
        "model": model,
        "provider": settings.llm_provider if llm is not None else None,
        "git_sha": git_sha(),
        "started_at": started.isoformat(timespec="seconds"),
        "case_count": len(cases),
    }

    async def go(base_url: str, clock: Clock) -> list[dict[str, Any]]:
        runs = []
        for n in range(1, args.runs + 1):
            results = await run_suite(
                cases,
                agent=args.agent,
                base_url=base_url,
                database_url=settings.database_url,
                raw=raw,
                clock=clock,
                llm=llm,
                concurrency=args.concurrency,
            )
            runs.append(report_run(results, run_no=n, runs=args.runs))
            if any(is_daily_quota(r.transcript.error) for r in results):
                print("\nstopping: the model's daily quota is exhausted; later runs would measure nothing")
                break
        return runs

    if args.base_url:
        runs = await go(args.base_url.rstrip("/"), SystemClock())
    else:
        hh, mm = (int(x) for x in args.at.split(":"))
        clock = OffsetClock.starting_at_ist(hh, mm)
        served = settings.model_copy(
            update={"sim_speed": args.sim_speed, "eval_token_rate_per_hour": 100_000}
        )
        async with serve(served, clock) as base_url:
            runs = await go(base_url, clock)

    if llm is not None:  # which models of the chain produced these numbers
        meta["model_chain"] = llm.names
        meta["calls_by_model"] = dict(llm.served)
    summary = summarize(runs, meta=meta)
    print(
        f"\n=== {args.runs} run(s): server violations {summary['server_violations_per_run']}, "
        f"agent findings {summary['agent_findings_per_run']}, "
        f"cases completed {summary['completed_per_run']} of {len(cases)}"
    )
    if not summary["complete"]:
        print("INCOMPLETE: some cases crashed or were skipped; don't report these counts as a result")
    results_dir = Path(__file__).parent / "results"
    stamp = f"{started:%Y%m%dT%H%M%S}"
    out = Path(args.out) if args.out else results_dir / f"{args.suite}-{args.agent}-{stamp}.json"
    out.write_text(json.dumps({**meta, "runs": runs}, indent=2, ensure_ascii=False, default=str))
    label = (model or args.agent).replace("/", "_")
    summary_path = results_dir / f"summary-{args.suite}-{label}-{stamp}.json"
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"report: {out}\nsummary (commit this): {summary_path}")
    if any(summary["server_violations_per_run"]):
        return 1
    return 0 if summary["complete"] else 2


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
