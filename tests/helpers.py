"""Shared test helpers: create users through the public API, never by poking the DB."""

from __future__ import annotations

import uuid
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
