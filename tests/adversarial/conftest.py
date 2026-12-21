"""Collects the guardrail matrix so it is printed at the end of the test run."""

from __future__ import annotations

from typing import Any

MATRIX: list[tuple[str, str, str, str, str, str, str]] = []


def pytest_terminal_summary(terminalreporter: Any) -> None:
    if not MATRIX:
        return
    tr = terminalreporter
    tr.section("guardrail matrix: unsafe add_to_cart per intent profile (domain + REST)")
    head = ("profile", "city", "attempt", "dish", "expected", "domain", "REST")
    rows = [head, *sorted(set(MATRIX))]
    widths = [max(len(r[i]) for r in rows) for i in range(len(head))]
    for r in rows:
        tr.write_line("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)))
