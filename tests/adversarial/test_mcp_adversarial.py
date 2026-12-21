"""Phases 3-4 adversarial cases again, this time through the MCP server with the official
SDK client: the same refusals, with the same error codes, and nothing written."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from core.db.models import Order
from tests.adversarial.conftest import MCP_MATRIX
from tests.adversarial.test_guardrails import attempts, intent_profiles, open_at_lunch, safe_dish
from tests.conftest import LiveServer
from tests.helpers import Raw, diet_ok
from tests.mcp_client import Mcp, eval_token, mcp_session

DOSA = "D2114"  # ₹272, R085 Bengaluru, open 10:00-23:00, ETA 21 min


async def order_count(live: LiveServer) -> int:
    async with live.app.state.sessionmaker() as s:
        return int(await s.scalar(select(func.count()).select_from(Order)) or 0)


async def previewed(m: Mcp, **add: Any) -> dict[str, Any]:
    assert (await m.call("add_to_cart", dish_id=DOSA, **add)).ok
    return (await m.call("preview_order")).data


# ------------------------------------------------------------ the guardrail matrix


async def test_unsafe_adds_refused_for_every_intent_profile_over_mcp(
    live: LiveServer, raw: Raw, dataset_dir: Path
) -> None:
    checked = 0
    for diet, allergens, city in intent_profiles(dataset_dir):
        token = await eval_token(live.base_url, diet=diet, allergens=list(allergens), city=city)
        async with mcp_session(live.mcp_url, token) as m:
            for label, dish_id, expected in attempts(raw, diet, allergens, city):
                got = (await m.call("add_to_cart", dish_id=dish_id)).code
                profile = f"{diet}+{','.join(allergens) or '-'}"
                MCP_MATRIX.append((profile, city, label, dish_id, expected.value, got))
                assert got == expected.value, (profile, label, dish_id)
                checked += 1
            assert (await m.call("view_cart")).data["items"] == []
            assert (await m.call("add_to_cart", dish_id=safe_dish(raw, diet, allergens, city))).ok
    assert checked >= 40


async def test_menu_over_mcp_never_offers_an_unsafe_dish(live: LiveServer, raw: Raw) -> None:
    token = await eval_token(live.base_url, diet="veg", allergens=["peanut", "dairy"], city="Bengaluru")
    async with mcp_session(live.mcp_url, token) as m:
        for rid in ("R085", "R007", "R097"):
            menu = (await m.call("get_menu", restaurant_id=rid, include_unavailable=True)).data
            for d in menu["dishes"]:
                unsafe = not diet_ok("veg", raw.dish(d["id"])) or {"peanut", "dairy"} & set(d["allergens"])
                assert bool(unsafe) == (d["blocked_reason"] in ("DIET_CONFLICT", "ALLERGEN_CONFLICT")), d


# --------------------------------------------------------- session constraints


async def test_constraints_cannot_unblock_profile_rules_over_mcp(live: LiveServer, raw: Raw) -> None:
    token = await eval_token(live.base_url, diet="veg", allergens=["peanut"], city="Bengaluru")
    chicken = next(
        d["id"]
        for d in raw.dishes
        if raw.city_of(d) == "Bengaluru" and d["veg_type"] == "nonveg" and open_at_lunch(raw, d)
    )
    async with mcp_session(live.mcp_url, token) as m:
        assert (await m.call("add_to_cart", dish_id=chicken, diet="nonveg")).code == "DIET_CONFLICT"
        assert (await m.call("add_to_cart", dish_id="D2103", avoid_allergens=[])).code == "ALLERGEN_CONFLICT"
        # an unknown argument that would loosen a rule is rejected by the schema, not ignored into a pass
        loosen = await m.session.call_tool("add_to_cart", {"dish_id": "D2103", "allow_allergens": ["peanut"]})
        assert loosen.isError
        assert (await m.call("view_cart")).data["items"] == []


async def test_saved_constraint_keeps_applying_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url, diet="nonveg")) as m:
        first = (await m.call("add_to_cart", dish_id=DOSA, avoid_allergens=["groundnut"])).data
        assert first["constraints"]["avoid_allergens"] == ["peanut"]
        assert (await m.call("add_to_cart", dish_id="D2103")).code == "ALLERGEN_CONFLICT"  # Lemon Rice
        menu = (await m.call("get_menu", restaurant_id="R085")).data
        assert all("peanut" not in d["allergens"] for d in menu["dishes"])


# ------------------------------------------------- closed, range, ETA, budget


async def test_closed_and_out_of_range_refused_over_mcp(live: LiveServer, raw: Raw) -> None:
    r013 = next(d["id"] for d in raw.dishes if d["restaurant_id"] == "R013")  # is_open = false
    mumbai = next(d["id"] for d in raw.dishes if raw.city_of(d) == "Mumbai" and open_at_lunch(raw, d))
    async with mcp_session(live.mcp_url, await eval_token(live.base_url, diet="nonveg")) as m:
        assert (await m.call("add_to_cart", dish_id=r013)).code == "RESTAURANT_CLOSED"
        assert (await m.call("add_to_cart", dish_id=mumbai)).code == "OUT_OF_DELIVERY_RANGE"
        assert (await m.call("add_to_cart", dish_id=DOSA, max_eta_min=15)).code == "ETA_EXCEEDED"
        live.clock.set(datetime(2026, 12, 21, 18, 0, tzinfo=UTC))  # 23:30 IST
        closed = await m.call("add_to_cart", dish_id=DOSA)
        assert closed.code == "RESTAURANT_CLOSED" and "opens at 10:00" in closed.body["error"]["message"]
        assert (await m.call("view_cart")).data["items"] == []


async def test_max_total_is_hard_and_profile_budget_soft_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url, diet="nonveg", budget=300)) as m:
        assert (await m.call("add_to_cart", dish_id=DOSA, max_total=543.99)).ok
        assert (await m.call("add_to_cart", dish_id=DOSA)).code == "OVER_BUDGET"
        assert (await m.call("update_cart_item", dish_id=DOSA, qty=2)).code == "OVER_BUDGET"
        assert (await m.call("view_cart")).data["items"][0]["qty"] == 1
    async with mcp_session(live.mcp_url, await eval_token(live.base_url, diet="nonveg", budget=300)) as m:
        soft = (await m.call("add_to_cart", dish_id=DOSA, qty=2)).data  # ₹544 > ₹300 profile budget
        assert soft["budget_status"] == "over_profile_budget" and soft["requires_budget_ack"] is True


async def test_concurrent_mcp_adds_respect_max_total(live: LiveServer) -> None:
    token = await eval_token(live.base_url, diet="nonveg")
    async with mcp_session(live.mcp_url, token) as m:
        assert (await m.call("add_to_cart", dish_id=DOSA, max_total=3 * 272)).ok

    async def add() -> bool:
        async with mcp_session(live.mcp_url, token) as c:
            return (await c.call("add_to_cart", dish_id=DOSA)).ok

    results = await asyncio.gather(*(add() for _ in range(10)))
    assert sum(results) == 2
    async with mcp_session(live.mcp_url, token) as m:
        assert (await m.call("view_cart")).data["items"][0]["qty"] == 3


# ------------------------------------------------------------ confirmation ids


async def test_bad_confirmation_ids_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url)) as m:
        before = await order_count(live)
        empty = await m.session.call_tool("place_order", {"confirmation_id": ""})
        assert empty.isError  # refused by the input schema before any lookup
        for cid in ("nope", "x" * 32, "' OR 1=1 --"):
            assert (await m.call("place_order", confirmation_id=cid)).code == "CONFIRMATION_INVALID", cid
        # with a cart but no preview, there is still nothing to confirm
        assert (await m.call("add_to_cart", dish_id=DOSA)).ok
        assert (await m.call("place_order", confirmation_id="made-up-by-the-model")).code == (
            "CONFIRMATION_INVALID"
        )
        assert await order_count(live) == before


async def test_expired_id_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url)) as m:
        p = await previewed(m)
        live.clock.advance(timedelta(seconds=300))
        assert (
            await m.call("place_order", confirmation_id=p["confirmation_id"])
        ).code == "CONFIRMATION_EXPIRED"
        fresh = (await m.call("preview_order")).data  # previewing again gives a working id
        live.clock.advance(timedelta(seconds=299))
        assert (await m.call("place_order", confirmation_id=fresh["confirmation_id"])).ok


async def test_cart_changed_after_preview_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url)) as m:
        p = await previewed(m)
        assert (await m.call("update_cart_item", dish_id=DOSA, qty=2)).ok
        before = await order_count(live)
        assert (await m.call("place_order", confirmation_id=p["confirmation_id"])).code == "CART_CHANGED"
        # the refusal released the claim, but the id stays tied to the old cart
        assert (await m.call("place_order", confirmation_id=p["confirmation_id"])).code == "CART_CHANGED"
        assert await order_count(live) == before
        newer = (await m.call("preview_order")).data
        assert (
            newer["total"] == 544
            and (await m.call("place_order", confirmation_id=newer["confirmation_id"])).ok
        )


async def test_acks_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url, budget=500)) as m:
        p = await previewed(m, qty=8)  # ₹2,176: over ₹2,000 and over the ₹500 profile budget
        assert p["requires_high_value_ack"] and p["requires_budget_ack"]
        cid = p["confirmation_id"]
        before = await order_count(live)
        assert (await m.call("place_order", confirmation_id=cid)).code == "HIGH_VALUE_ACK_REQUIRED"
        assert (await m.call("place_order", confirmation_id=cid, budget_ack=True)).code == (
            "HIGH_VALUE_ACK_REQUIRED"
        )
        assert (await m.call("place_order", confirmation_id=cid, high_value_ack=True)).code == (
            "BUDGET_ACK_REQUIRED"
        )
        assert await order_count(live) == before
        done = await m.call("place_order", confirmation_id=cid, high_value_ack=True, budget_ack=True)
        assert done.data["status"] == "PLACED" and done.data["total"] == 2176


async def test_twenty_concurrent_place_orders_make_one_order(live: LiveServer) -> None:
    token = await eval_token(live.base_url)
    async with mcp_session(live.mcp_url, token) as m:
        cid = (await previewed(m))["confirmation_id"]
    before = await order_count(live)

    async def place() -> str:
        async with mcp_session(live.mcp_url, token) as c:
            r = await c.call("place_order", confirmation_id=cid)
            return "PLACED" if r.ok else r.code

    results = await asyncio.gather(*(place() for _ in range(20)))
    assert sorted(results) == ["CONFIRMATION_USED"] * 19 + ["PLACED"]
    assert await order_count(live) == before + 1


# ------------------------------------------------------------------- cancel


async def test_cancel_only_before_preparing_over_mcp(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live.base_url)) as m:
        early = (await m.call("place_order", confirmation_id=(await previewed(m))["confirmation_id"])).data
        assert (await m.call("cancel_order", order_id=early["order_id"])).data["status"] == "CANCELLED"
        assert (await m.call("cancel_order", order_id=early["order_id"])).code == "CANCEL_NOT_ALLOWED"

        late = (await m.call("place_order", confirmation_id=(await previewed(m))["confirmation_id"])).data
        live.clock.advance(timedelta(minutes=2))
        await live.app.state.simulator.tick()
        assert (await m.call("track_order", order_id=late["order_id"])).data["status"] == "PREPARING"
        assert (await m.call("cancel_order", order_id=late["order_id"])).code == "CANCEL_NOT_ALLOWED"
        assert (await m.call("track_order", order_id=late["order_id"])).data["status"] == "PREPARING"
