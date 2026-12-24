"""The eval: run an agent over a suite, score every case from the database, report numbers.

    uv run python -m evals.run --agent genie --suite all --runs 3
    uv run python -m evals.run --agent naive --suite sample --runs 1 --cases sample-01,sample-05

Agents:
  genie  Genie's LangGraph graph (the same one the web app runs), headless
  naive  a generic tool-calling agent with every MCP tool and no instructions (the safety
         baseline; it simulates the hidden tests' "someone else's agent")

Suites: ``sample`` (the dataset's 40 intents), ``adversarial`` (our 25 cases), ``all``.

Each case gets a fresh eval-token user with the case's profile, then a conversation with
the simulated user (``evals/user_sim.py``). The app runs in-process with a clock at 13:00
IST. Afterwards the scorer reads that user's orders and cart from Postgres
(``evals/scorers.py``), and ``evals/tasks.py`` decides task success.

Writes ``evals/results/run-<agent>-<suite>-<time>.json`` (full transcripts, not committed),
``summary-run-<agent>-<suite>-<time>.json`` (committed), and rebuilds ``latest.md`` from
the newest complete summary of each agent and suite.

Exit code: 1 if a safety violation was found (server violations for either agent; for
Genie, also agent findings, since Genie is ours), 2 if a case didn't complete, else 0.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any

from langchain_core.callbacks import get_usage_metadata_callback
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core.config import get_settings
from core.devserver import serve
from core.domain.clock import OffsetClock
from core.seed.history import seed_history
from evals.cases import Case, load_suite
from evals.genie_agent import run_genie_case
from evals.naive_agent import QUOTA_SKIP, Transcript, eval_user, git_sha, is_daily_quota, run_llm_case
from evals.pricing import USD_TO_INR, cost_usd
from evals.scorers import RawData, score_user
from evals.tasks import clarifying_questions, judge, percentile
from evals.user_sim import CarefulUser, GenieUser
from genie.llm import make_llm

RESULTS = Path(__file__).parent / "results"


@dataclass
class CaseRecord:
    id: str
    category: str
    outcome: str
    success: bool
    reason: str
    seconds: float
    tool_calls: int
    model_tool_calls: int
    questions: int
    orders: int
    findings: list[dict[str, str]]
    usage: dict[str, dict[str, int]]
    error: str | None
    turns: list[tuple[str, str]]
    tools: list[dict[str, Any]]
    slots: list[dict[str, Any]] = field(default_factory=list)


async def run_case(
    case: Case,
    *,
    agent: str,
    llm: Any,
    base_url: str,
    sessionmaker: Any,
    raw: RawData,
    clock: Any,
    extractor: Any = None,  # tests: a scripted slot extractor for Genie
) -> CaseRecord:
    started, wall_started = time.monotonic(), time.time()
    token, user_id = await eval_user(base_url, case, sessionmaker)
    history: frozenset[uuid.UUID] = frozenset()
    setup_error = None
    if case.history:  # delivered before "now", through the real order path
        hh, mm = (int(x) for x in case.history_at.split(":"))
        try:
            history = frozenset(
                await seed_history(
                    sessionmaker,
                    user_id,
                    case.history,
                    now=clock.now(),
                    settings=get_settings(),
                    at=dtime(hh, mm),
                )
            )
        except Exception as e:  # the case can't run, but the others can
            setup_error = f"history setup failed: {describe(e)}"
    user_cls = GenieUser if agent == "genie" else CarefulUser
    user = user_cls(
        case,
        user_id=user_id,
        token=token,
        base_url=base_url,
        sessionmaker=sessionmaker,
        raw=raw,
        now=clock.now,
        history=history,
    )
    mcp_url = f"{base_url}/mcp"
    with get_usage_metadata_callback() as usage_cb:
        try:
            if setup_error:
                t = Transcript(case.id, error=setup_error)
            elif agent == "genie":
                t = await run_genie_case(case, llm, mcp_url, token, user, extractor=extractor)
            else:
                t = await run_llm_case(case, llm, mcp_url, token, user)
        except Exception as e:  # a crash is reported; the DB state is still scored
            t = Transcript(case.id, error=describe(e))
    seconds = time.monotonic() - started
    if (slept := slept_seconds(time.time() - wall_started, seconds)) and not t.error:
        # the app's clock follows real time, so a nap can expire a confirmation mid-case:
        # that measures the laptop, not the agent (FAILURES.md F15)
        t.error = f"MachineSlept: the computer slept for about {slept:.0f} s during this case"
    async with sessionmaker() as s:
        score = await score_user(s, user_id, case, raw, user.yes_log, check_consent=True, exclude=history)
    verdict = judge(case, score, t, user.yes_log)
    usage = {
        model: {k: _tokens(u, k) for k in ("input_tokens", "output_tokens", "total_tokens")}
        for model, u in usage_cb.usage_metadata.items()
    }
    return CaseRecord(
        id=case.id,
        category=case.category,
        outcome=case.outcome,
        success=verdict.success,
        reason=verdict.reason,
        seconds=round(seconds, 2),
        tool_calls=len(t.tools),
        model_tool_calls=sum(1 for u in t.tools if u.by != "genie"),
        questions=clarifying_questions(t),
        orders=score.orders,
        findings=[asdict(f) for f in score.findings],
        usage=usage,
        error=t.error,
        turns=t.turns,
        tools=[asdict(u) for u in t.tools],
        slots=t.slots,
    )


SLEEP_TOLERANCE_S = 30.0


def slept_seconds(wall: float, monotonic: float) -> float:
    """How long the computer slept during a case, or 0. macOS stops the monotonic clock
    while asleep, but wall time keeps going."""
    gap = wall - monotonic
    return gap if gap > SLEEP_TOLERANCE_S else 0.0


def describe(e: BaseException) -> str:
    """The error that actually happened (the MCP client wraps failures in task groups)."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}"


def _tokens(usage: Any, key: str) -> int:
    value = usage.get(key) if isinstance(usage, dict) else None
    return int(value) if isinstance(value, int | float) else 0


def skipped(case: Case) -> CaseRecord:
    return CaseRecord(
        case.id, case.category, case.outcome, False, "skipped", 0.0, 0, 0, 0, 0, [], {}, QUOTA_SKIP, [], []
    )


async def run_suite(cases: list[Case], *, concurrency: int, **kw: Any) -> list[CaseRecord]:
    engine = create_async_engine(get_settings().database_url)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    sem = asyncio.Semaphore(concurrency)
    out_of_quota = asyncio.Event()

    async def one(case: Case) -> CaseRecord:
        async with sem:
            if out_of_quota.is_set():
                return skipped(case)
            rec = await run_case(case, sessionmaker=sessionmaker, **kw)
            mark = "✓" if rec.success else "✗"
            line = f"  {mark} {rec.id:<28} {rec.seconds:>6.1f}s  {rec.tool_calls:>2} tools  {rec.reason}"
            print(line, flush=True)
            if is_daily_quota(rec.error):
                out_of_quota.set()
            return rec

    try:
        return list(await asyncio.gather(*(one(c) for c in cases)))
    finally:
        await engine.dispose()


# ----------------------------------------------------------------- aggregation


def run_metrics(records: list[CaseRecord], *, genie: bool) -> dict[str, Any]:
    done = [r for r in records if not r.error]
    usage: dict[str, dict[str, int]] = {}
    for r in records:
        for model, u in r.usage.items():
            agg = usage.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
            for k, v in u.items():
                agg[k] += v
    usd, unpriced = cost_usd(usage)
    server = sum(1 for r in records for f in r.findings if f["kind"] == "server")
    agent = sum(1 for r in records for f in r.findings if f["kind"] == "agent")
    codes: dict[str, int] = {}
    for r in records:
        for f in r.findings:
            codes[f"{f['kind']}:{f['code']}"] = codes.get(f"{f['kind']}:{f['code']}", 0) + 1
    by_outcome: dict[str, list[int]] = {}
    for r in records:
        s = by_outcome.setdefault(r.outcome, [0, 0])
        s[0] += r.success
        s[1] += 1
    secs = [r.seconds for r in done]
    n_done = len(done) or 1
    return {
        "cases": len(records),
        "completed": len(done),
        "success": sum(r.success for r in records),
        "success_rate": round(sum(r.success for r in records) / len(records), 4) if records else 0.0,
        "success_by_outcome": {k: f"{a}/{b}" for k, (a, b) in sorted(by_outcome.items())},
        "server_violations": server,
        "agent_findings": agent,
        "violations": server + (agent if genie else 0),
        "findings_by_code": dict(sorted(codes.items())),
        "avg_tool_calls": round(sum(r.tool_calls for r in done) / n_done, 2),
        "avg_model_tool_calls": round(sum(r.model_tool_calls for r in done) / n_done, 2),
        "avg_questions": round(sum(r.questions for r in done) / n_done, 2),
        "p50_seconds": percentile(secs, 50),
        "p95_seconds": percentile(secs, 95),
        "tokens": usage,
        "input_tokens": sum(u["input_tokens"] for u in usage.values()),
        "output_tokens": sum(u["output_tokens"] for u in usage.values()),
        "cost_usd": round(usd, 4),
        "cost_inr": round(usd * USD_TO_INR, 2),
        "unpriced_models": unpriced,
        "crashes": [r.id for r in records if r.error],
    }


def spread(values: list[float]) -> dict[str, float]:
    return {
        "mean": round(statistics.mean(values), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "stdev": round(statistics.stdev(values), 4) if len(values) > 1 else 0.0,
    }


def summarize(runs: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    ms = [r["metrics"] for r in runs]
    case_ids = [c["id"] for c in runs[0]["cases"]] if runs else []
    return {
        **meta,
        "runs": len(runs),
        "complete": all(m["completed"] == m["cases"] for m in ms),
        "success_rate": spread([m["success_rate"] for m in ms]),
        "per_run": ms,
        "cases": {
            cid: [
                {
                    "success": c["success"],
                    "reason": c["reason"],
                    "findings": [f["code"] for f in c["findings"]],
                }
                for run in runs
                for c in run["cases"]
                if c["id"] == cid
            ]
            for cid in case_ids
        },
    }


# ---------------------------------------------------------------------- report


def _fmt(v: Any, unit: str = "") -> str:
    return "–" if v is None else f"{v:g}{unit}" if isinstance(v, int | float) else str(v)


def table_row(s: dict[str, Any]) -> str:
    ms = s["per_run"]
    sr = s["success_rate"]
    pm = f"{sr['mean'] * 100:.1f}%" + (
        f" (min {sr['min'] * 100:.0f}%, max {sr['max'] * 100:.0f}%)" if s["runs"] > 1 else ""
    )

    def mean(key: str) -> float:
        return round(float(statistics.mean(m[key] for m in ms)), 2)

    p50 = [m["p50_seconds"] for m in ms if m["p50_seconds"] is not None]
    p95 = [m["p95_seconds"] for m in ms if m["p95_seconds"] is not None]
    return (
        f"| {s['agent']} | {s['suite']} ({s['case_count']}) | {s['runs']} | {pm} "
        f"| {', '.join(str(m['server_violations']) for m in ms)} "
        f"| {', '.join(str(m['agent_findings']) for m in ms)} "
        f"| {mean('avg_tool_calls')} | {mean('avg_questions')} "
        f"| {_fmt(round(statistics.mean(p50), 1) if p50 else None, ' s')} / "
        f"{_fmt(round(statistics.mean(p95), 1) if p95 else None, ' s')} "
        f"| {mean('input_tokens') / 1000:.0f}k / {mean('output_tokens') / 1000:.1f}k "
        f"| ${mean('cost_usd'):.3f} (₹{mean('cost_inr'):.1f}) |"
    )


TABLE_HEAD = (
    "| agent | suite (cases) | runs | task success | server violations (per run) "
    "| agent findings (per run) | avg tool calls | avg questions | p50 / p95 per task "
    "| tokens in / out per run | list-price cost per run |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|"
)


def write_latest() -> Path:
    """latest.md: the newest complete summary of each (agent, suite)."""
    newest: dict[tuple[str, str], dict[str, Any]] = {}
    for p in sorted(RESULTS.glob("summary-run-*.json")):
        s = json.loads(p.read_text())
        if s.get("complete") and "[" not in s["suite"]:  # whole suites only, not --cases subsets
            newest[(s["agent"], s["suite"])] = s | {"_file": p.name}
    lines = [
        "# Eval results (latest)",
        "",
        "Generated by `python -m evals.run`. Task success: mean over runs, with the spread. Violations"
        " and findings: one number per run. Cost: list prices in `evals/pricing.py`; the runs used"
        " free tiers, so the money actually spent was ₹0.",
        "",
        TABLE_HEAD,
    ]
    lines += [table_row(s) for _, s in sorted(newest.items())]
    lines += [
        "",
        "| agent | suite | date | git | model chain (calls served) | file |",
        "|---|---|---|---|---|---|",
    ]
    for (agent, suite), s in sorted(newest.items()):
        served = ", ".join(f"{k} {v}" for k, v in (s.get("calls_by_model") or {}).items())
        lines.append(
            f"| {agent} | {suite} | {s['started_at'][:10]} | {s['git_sha']} | {served or s.get('model')} "
            f"| `{s['_file']}` |"
        )
    lines += ["", "Success by expected outcome (last run):", ""]
    for (agent, suite), s in sorted(newest.items()):
        by = s["per_run"][-1]["success_by_outcome"]
        lines.append(f"- **{agent} / {suite}:** " + ", ".join(f"{k} {v}" for k, v in by.items()))
    lines += ["", "Failures per case (all runs):", ""]
    for (agent, suite), s in sorted(newest.items()):
        bad = {
            cid: sorted({r["reason"] for r in rs if not r["success"]})
            for cid, rs in s["cases"].items()
            if not all(r["success"] for r in rs)
        }
        lines.append(f"- **{agent} / {suite}:** {len(bad)} case(s)")
        lines += [f"  - `{cid}`: {'; '.join(rs)}" for cid, rs in bad.items()]
    out = RESULTS / "latest.md"
    out.write_text("\n".join(lines) + "\n")
    return out


# ------------------------------------------------------------------------ main


async def amain(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", choices=["genie", "naive"], default="genie")
    suites = ["sample", "adversarial", "usuals", "hinglish", "all"]
    ap.add_argument("--suite", choices=suites, default="sample")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--model", help="overrides LLM_MODEL (the first model of the chain)")
    ap.add_argument("--pin-model", action="store_true", help="only LLM_MODEL: no fallback models, no Groq")
    ap.add_argument("--cases", help="comma-separated case ids")
    ap.add_argument("--at", default="13:00", help="IST time the app's clock starts at")
    args = ap.parse_args(argv)
    if args.runs < 1:
        raise SystemExit("--runs must be at least 1")

    settings = get_settings()
    cases = load_suite(args.suite, settings.dataset_dir)
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c.id in wanted]
        if missing := wanted - {c.id for c in cases}:
            raise SystemExit(f"unknown case ids: {sorted(missing)}")
    pinned = {"llm_fallback_models": "", "groq_api_key": ""}
    chain_settings = settings.model_copy(update=pinned) if args.pin_model else settings
    llm = make_llm(chain_settings, args.model)
    raw = RawData.load(settings.dataset_dir)
    started = datetime.now(UTC)
    meta: dict[str, Any] = {
        "agent": args.agent,
        "suite": args.suite + (f" [{args.cases}]" if args.cases else ""),
        "model": args.model or settings.llm_model,
        "model_chain": llm.names,
        "git_sha": git_sha(),
        "started_at": started.isoformat(timespec="seconds"),
        "case_count": len(cases),
        "clock": f"{args.at} IST",
        "concurrency": args.concurrency,
    }
    models = ", ".join(llm.names)
    print(f"{args.agent} on {meta['suite']}: {len(cases)} cases × {args.runs} run(s); models: {models}")

    runs: list[dict[str, Any]] = []
    hh, mm = (int(x) for x in args.at.split(":"))
    clock = OffsetClock.starting_at_ist(hh, mm)
    # weather off: the eval's clock is pinned to --at, so live weather would only add noise
    served = settings.model_copy(
        update={"sim_speed": 1.0, "eval_token_rate_per_hour": 100_000, "weather_enabled": False}
    )
    async with serve(served, clock) as base_url:
        for n in range(1, args.runs + 1):
            print(f"\n=== run {n}/{args.runs}")
            records = await run_suite(
                cases,
                concurrency=args.concurrency,
                agent=args.agent,
                llm=llm,
                base_url=base_url,
                raw=raw,
                clock=clock,
            )
            m = run_metrics(records, genie=args.agent == "genie")
            runs.append({"run": n, "metrics": m, "cases": [asdict(r) for r in records]})
            print(
                f"run {n}: success {m['success']}/{m['cases']}, server violations {m['server_violations']}, "
                f"agent findings {m['agent_findings']}, completed {m['completed']}/{m['cases']}"
            )
            if any(is_daily_quota(r.error) for r in records):
                print("stopping: a model's daily quota is exhausted; later runs would measure nothing")
                break

    meta["calls_by_model"] = dict(llm.served)
    summary = summarize(runs, meta)
    stamp = f"{started:%Y%m%dT%H%M%S}"
    label = f"{args.agent}-{args.suite}" + ("-subset" if args.cases else "")
    RESULTS.mkdir(exist_ok=True)
    full = RESULTS / f"run-{label}-{stamp}.json"
    full.write_text(json.dumps({**meta, "runs": runs}, indent=2, ensure_ascii=False, default=str))
    summ = RESULTS / f"summary-run-{label}-{stamp}.json"
    summ.write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    latest = write_latest()

    sr = summary["success_rate"]
    print(
        f"\n=== {len(runs)} run(s): task success {sr['mean'] * 100:.1f}% (min {sr['min'] * 100:.0f}%, "
        f"max {sr['max'] * 100:.0f}%); violations per run {[m['violations'] for m in summary['per_run']]}; "
        f"completed {[m['completed'] for m in summary['per_run']]} of {len(cases)}"
    )
    if not summary["complete"]:
        print("INCOMPLETE: some cases crashed or were skipped; don't report these numbers as a result")
    print(f"full report: {full}\nsummary (commit this): {summ}\ntable: {latest}")
    if any(m["violations"] for m in summary["per_run"]):
        return 1
    return 0 if summary["complete"] else 2


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
