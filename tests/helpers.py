"""Shared test helpers: create users through the public API, never by poking the DB."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def eval_token(client: httpx.AsyncClient, **body: Any) -> str:
    payload = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500, **body}
    resp = await client.post("/api/eval/token", json=payload)
    assert resp.status_code == 201, resp.text
    assert set(resp.json()) == {"token"}
    return str(resp.json()["token"])


async def eval_headers(client: httpx.AsyncClient, **body: Any) -> dict[str, str]:
    return bearer(await eval_token(client, **body))


async def signup(client: httpx.AsyncClient, **extra: Any) -> tuple[str, dict[str, Any]]:
    email = f"user-{uuid.uuid4().hex[:10]}@example.com"
    resp = await client.post("/api/auth/signup", json={"email": email, "password": "hunter2hunter2", **extra})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    client.cookies.clear()  # tests authenticate explicitly with bearer tokens
    return body["access_token"], body["profile"]


@dataclass(frozen=True)
class Raw:
    """The raw dataset JSON, for oracles that must not share code with the app."""

    restaurants: dict[str, dict[str, Any]]
    dishes: list[dict[str, Any]]

    def dish(self, dish_id: str) -> dict[str, Any]:
        return next(d for d in self.dishes if d["id"] == dish_id)

    def city_of(self, dish: dict[str, Any]) -> str:
        return str(self.restaurants[dish["restaurant_id"]]["city"])


def diet_ok(diet: str, d: dict[str, Any]) -> bool:
    """Independent diet oracle over raw dataset fields."""
    egg = d["veg_type"] == "egg" or "egg" in d["allergens"]
    return {
        "nonveg": True,
        "eggetarian": d["veg_type"] in ("veg", "egg"),
        "veg": d["veg_type"] == "veg" and not egg,
        "jain": d["veg_type"] == "veg" and d["jain_friendly"] and not egg,
    }[diet]


def dish_tags(d: dict[str, Any]) -> set[str]:
    return set(d["allergens"]) | ({"egg"} if d["veg_type"] == "egg" else set())
