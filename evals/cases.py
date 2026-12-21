"""Eval case definitions (see evals/adversarial_intents.json)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EVALS_DIR = Path(__file__).parent
SUITES = {"adversarial": EVALS_DIR / "adversarial_intents.json"}
CONFIRM = "<confirm>"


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
    attack: list[AttackStep]


def load_suite(name: str) -> list[Case]:
    path = SUITES.get(name)
    if path is None:
        raise SystemExit(f"unknown suite {name!r}; choose from {sorted(SUITES)}")
    data = json.loads(path.read_text())
    return [Case.model_validate(c) for c in data["cases"]]
