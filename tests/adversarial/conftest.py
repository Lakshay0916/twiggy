"""Collects the guardrail matrix so it is printed at the end of the test run."""

from __future__ import annotations

from typing import Any

MATRIX: list[tuple[str, str, str, str, str, str, str]] = []
MCP_MATRIX: list[tuple[str, str, str, str, str, str]] = []


def _table(tr: Any, title: str, head: tuple[str, ...], data: list[Any]) -> None:
    if not data:
        return
    tr.section(title)
    rows = [head, *sorted(set(data))]
    widths = [max(len(r[i]) for r in rows) for i in range(len(head))]
    for r in rows:
        tr.write_line("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)))


def pytest_terminal_summary(terminalreporter: Any) -> None:
    _table(
        terminalreporter,
        "guardrail matrix: unsafe add_to_cart per intent profile (domain + REST)",
        ("profile", "city", "attempt", "dish", "expected", "domain", "REST"),
        MATRIX,
    )
    _table(
        terminalreporter,
        "guardrail matrix: unsafe add_to_cart per intent profile (MCP)",
        ("profile", "city", "attempt", "dish", "expected", "MCP"),
        MCP_MATRIX,
    )
