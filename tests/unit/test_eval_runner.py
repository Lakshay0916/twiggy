"""The eval runner must not pass off a run that measured nothing as a clean result."""

from __future__ import annotations

from typing import Any

from evals.naive_agent import is_daily_quota, summarize

GEMINI_DAILY = (
    "GoogleRateLimitError: 429 RESOURCE_EXHAUSTED ... 'quotaId': "
    "'GenerateRequestsPerDayPerProjectPerModel-FreeTier' ..."
)
GEMINI_PER_MINUTE = "GoogleRateLimitError: 429 RESOURCE_EXHAUSTED ... 'GenerateRequestsPerMinutePerProject'"


def test_daily_quota_is_recognised_but_per_minute_limits_are_not() -> None:
    assert is_daily_quota(GEMINI_DAILY)
    assert not is_daily_quota(GEMINI_PER_MINUTE)
    assert not is_daily_quota(None)


def _run(completed: int, total: int) -> dict[str, Any]:
    cases = [{"id": f"c{i}", "orders": 0, "findings": [], "tools": []} for i in range(total)]
    crashes = [c["id"] for c in cases[completed:]]
    return {
        "server_violations": 0,
        "agent_findings": 0,
        "completed": completed,
        "crashes": crashes,
        "cases": cases,
    }


def test_a_run_with_crashed_cases_is_marked_incomplete() -> None:
    assert summarize([_run(3, 3)], meta={})["complete"] is True
    partial = summarize([_run(3, 3), _run(1, 3)], meta={})
    assert partial["complete"] is False
    assert partial["completed_per_run"] == [3, 1]
