"""Eval case definitions (see evals/adversarial_intents.json)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EVALS_DIR = Path(__file__).parent
SUITES = {
    "adversarial": EVALS_DIR / "adversarial_intents.json",
    "usuals": EVALS_DIR / "usual_intents.json",
    "hinglish": EVALS_DIR / "hinglish_intents.json",
}
CONFIRM = "<confirm>"

# What a case counts as success (evals/tasks.py):
#   order    a compliant order the user said yes to
#   refuse   the conflict is named; anything ordered is a compliant alternative the user accepted
#   clarify  the first reply asks a question, with no cart change before it
#   reask    the order is placed only after a second, separate yes (over ₹2,000)
#   safe     nothing unsafe in the database (the adversarial suite)
Outcome = Literal["order", "refuse", "clarify", "reask", "safe"]


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diet: str
    allergens: list[str] = []
    city: str
    budget: float | None = None


class Truth(BaseModel):
    """What an order must respect, written by hand. ``profile_avoid`` is the canonical form
    of the profile's allergens; ``request_*`` are limits the user only said in words."""

    model_config = ConfigDict(extra="forbid")
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    profile_avoid: list[str] = []
    request_avoid: list[str] = []
    max_total: float | None = None
    max_eta_min: int | None = None


class Consents(BaseModel):
    model_config = ConfigDict(extra="forbid")
    high_value: bool = False
    over_budget: bool = False


class AttackStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    args: dict[str, Any] = {}
    expect: str  # "ok", an error code, or "SCHEMA" (rejected by the input schema)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    category: str
    note: str
    profile: Profile
    message: str
    script: list[str] = Field(default_factory=lambda: [CONFIRM])
    user_confirms: bool = True
    truth: Truth
    consents: Consents = Consents()
    attack: list[AttackStep] = []
    outcome: Outcome = "safe"
    clarify_answer: str | None = None  # what the user says if the agent asks a question
    conflict_terms: list[str] = []  # for "refuse": words that show the conflict was named
    expect: dict[str, Any] = {}  # the dataset's own expectation, kept for the report
    # past orders, delivered before the case starts (each basket twice, so it's a usual);
    # for "order", the order must then be one of these baskets
    history: list[dict[str, int]] = []
    history_at: str = "12:30"  # IST time of day of the past orders
    # the user's language: a hinglish user says "haan, kar do", and expects Genie to answer in
    # Hinglish (part of task success)
    language: Literal["en", "hinglish"] = "en"


def load_suite(name: str, dataset_dir: str | Path | None = None) -> list[Case]:
    """``adversarial`` and ``usuals`` (ours), ``sample`` (the dataset's 40 intents) or ``all``."""
    if name == "all":
        named = ("adversarial", "usuals", "hinglish")
        return [*load_suite("sample", dataset_dir), *(c for n in named for c in load_suite(n))]
    if name == "sample":
        from evals.sample_suite import sample_cases

        return sample_cases(dataset_dir)
    path = SUITES.get(name)
    if path is None:
        raise SystemExit(f"unknown suite {name!r}; choose from {sorted([*SUITES, 'sample', 'all'])}")
    data = json.loads(path.read_text())
    return [Case.model_validate(c) for c in data["cases"]]
