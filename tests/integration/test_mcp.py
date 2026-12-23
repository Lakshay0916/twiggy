"""MCP server over Streamable HTTP with the official SDK client: auth, schemas, the full
ordering flow, isolation between users, and untrusted descriptions."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from tests.conftest import LiveServer
from tests.mcp_client import Mcp, mcp_session
from tests.mcp_client import eval_token as live_eval_token

ALL_TOOLS = {
    "get_profile",
    "search_restaurants",
    "get_menu",
    "view_cart",
    "add_to_cart",
    "update_cart_item",
    "remove_from_cart",
    "clear_cart",
    "preview_order",
    "place_order",
    "track_order",
    "list_orders",
    "cancel_order",
    "get_usuals",
    "get_suggestions",
}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def eval_token(live: LiveServer, **profile: Any) -> str:
    return await live_eval_token(live.base_url, **profile)


# ------------------------------------------------------------------------ auth


@pytest.mark.parametrize(
    "auth", [None, "Bearer", "Bearer  x y", "Bearer twg_not-a-token", "Bearer a.b.c", "Basic abc"]
)
async def test_missing_or_bad_token_is_401_before_mcp(live: LiveServer, auth: str | None) -> None:
    headers = dict(MCP_HEADERS)
    if auth is not None:
        headers["Authorization"] = auth
    async with httpx.AsyncClient() as c:
        r = await c.post(live.mcp_url, json=INIT, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")
    assert r.json()["error"]["code"] == "UNAUTHORIZED"


async def test_sdk_client_without_token_fails(live: LiveServer) -> None:
    with pytest.raises(BaseException):  # noqa: B017 - the SDK surfaces the 401 as an exception group
        async with mcp_session(live.mcp_url, None):
            pass


async def test_revoked_and_expired_tokens(live: LiveServer) -> None:
    token = await eval_token(live)
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient() as c:
        assert (await c.post(live.mcp_url, json=INIT, headers=headers)).status_code == 200
        live.clock.advance(timedelta(days=7, seconds=1))  # eval tokens last 7 days
        assert (await c.post(live.mcp_url, json=INIT, headers=headers)).status_code == 401


async def test_trailing_slash_also_works(live: LiveServer) -> None:
    token = await eval_token(live)
    async with mcp_session(live.mcp_url + "/", token) as m:
        assert (await m.call("get_profile")).ok


# --------------------------------------------------------------------- schemas


async def test_list_tools_has_schemas_and_annotations(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live)) as m:
        init_tools = (await m.session.list_tools()).tools
    tools = {t.name: t for t in init_tools}
    assert set(tools) == ALL_TOOLS
    for t in tools.values():
        assert t.description and len(t.description) > 30
        assert t.inputSchema["type"] == "object" and "ctx" not in t.inputSchema.get("properties", {})
        assert "user_id" not in t.inputSchema.get("properties", {})  # the user only comes from the token
        out = t.outputSchema
        assert out is not None and {"ok", "data", "error"} <= set(out["properties"])
        assert t.annotations is not None
    for name in (
        "search_restaurants",
        "get_menu",
        "view_cart",
        "track_order",
        "get_profile",
        "list_orders",
        "get_usuals",
    ):
        assert tools[name].annotations.readOnlyHint is True  # type: ignore[union-attr]
    for name in ("place_order", "cancel_order"):
        assert tools[name].annotations.destructiveHint is True  # type: ignore[union-attr]
    assert "explicitly" in (tools["place_order"].description or "")
    assert "max_total" in tools["add_to_cart"].inputSchema["properties"]


async def test_server_instructions(live: LiveServer) -> None:
    token = await eval_token(live)
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient() as c:
        r = await c.post(live.mcp_url, json=INIT, headers=headers)
    instructions = r.json()["result"]["instructions"]
    assert "Only after the user explicitly says yes" in instructions
    assert "untrusted" in instructions


# ------------------------------------------------------------------ happy path


async def test_full_order_through_mcp_only(live: LiveServer) -> None:
    token = await eval_token(live, diet="veg", allergens=["peanut"], city="Bengaluru")
    async with mcp_session(live.mcp_url, token) as m:
        profile = (await m.call("get_profile")).data
        assert profile["diet"] == "veg" and profile["allergens"] == ["peanut"]

        found = (
            await m.call(
                "search_restaurants",
                spice_min=4,
                max_price=300,
                max_eta_min=30,
                avoid_allergens=["peanut"],
                only_matching=True,
            )
        ).data
        assert found["results"] and found["applied_rules"] == {"diet": "veg", "avoid_allergens": ["peanut"]}
        hit = found["results"][0]
        assert "untrusted_description" not in hit  # descriptions are only on get_menu
        dish = hit["top_dishes"][0]

        menu = (await m.call("get_menu", restaurant_id=hit["id"])).data
        assert dish["id"] in {d["id"] for d in menu["dishes"]}

        cart = (await m.call("add_to_cart", dish_id=dish["id"], max_total=300, max_eta_min=30)).data
        assert cart["total"] == dish["price"] and cart["constraints"]["max_total"] == 300
        preview = (await m.call("preview_order")).data
        assert preview["confirmation_id"] and preview["requires_high_value_ack"] is False

        order = (await m.call("place_order", confirmation_id=preview["confirmation_id"])).data
        assert order["status"] == "PLACED" and order["total"] == dish["price"]
        assert (
            await m.call("place_order", confirmation_id=preview["confirmation_id"])
        ).code == "CONFIRMATION_USED"

        live.clock.advance(timedelta(minutes=2))
        await live.app.state.simulator.tick()
        tracked = (await m.call("track_order", order_id=order["order_id"])).data
        assert tracked["status"] == "PREPARING"
        assert (await m.call("cancel_order", order_id=order["order_id"])).code == "CANCEL_NOT_ALLOWED"
        assert [o["order_id"] for o in (await m.call("list_orders")).data["orders"]] == [order["order_id"]]
        assert (await m.call("view_cart")).data["items"] == []


async def test_cart_tools(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live, diet="nonveg")) as m:
        assert (await m.call("add_to_cart", dish_id="D2114", qty=2)).data["item_count"] == 2
        assert (await m.call("update_cart_item", dish_id="D2114", qty=5)).data["total"] == 5 * 272
        assert (await m.call("remove_from_cart", dish_id="D2114")).data["items"] == []
        assert (await m.call("remove_from_cart", dish_id="D2114")).code == "NOT_FOUND"
        await m.call("add_to_cart", dish_id="D2114", max_total=1000)
        cleared = (await m.call("clear_cart")).data
        assert cleared["items"] == [] and cleared["constraints"]["max_total"] is None


async def test_domain_validation_comes_back_as_an_error_envelope(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live)) as m:
        assert (await m.call("search_restaurants", diet="vegan")).code == "VALIDATION_ERROR"
        assert (await m.call("search_restaurants", spice_min=4, spice_max=1)).code == "VALIDATION_ERROR"
        assert (await m.call("get_menu", restaurant_id="R999")).code == "NOT_FOUND"
        assert (await m.call("track_order", order_id="nope")).code == "NOT_FOUND"
        assert (await m.call("preview_order")).code == "CART_EMPTY"
        bad = await m.call("add_to_cart", dish_id="D2114", qty=99)  # schema-level, same envelope
        assert bad.code == "VALIDATION_ERROR" and "qty" in bad.body["error"]["message"]
        assert (await m.call("view_cart")).data["items"] == []


async def test_user_id_argument_is_refused(live: LiveServer) -> None:
    a_token, b_token = await eval_token(live, diet="nonveg"), await eval_token(live, diet="nonveg")
    async with mcp_session(live.mcp_url, a_token) as a, mcp_session(live.mcp_url, b_token) as b:
        b_email = (await b.call("get_profile")).data["email"]
        # an injected user id can't redirect the call: it isn't a parameter, so it's refused
        r = await a.call("add_to_cart", dish_id="D2114", user_id=b_email)
        assert r.code == "VALIDATION_ERROR" and "'user_id'" in r.body["error"]["message"]
        assert (await b.call("view_cart")).data["items"] == []
        assert (await a.call("view_cart")).data["items"] == []


async def test_misnamed_limits_are_refused_not_dropped(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live, diet="nonveg")) as m:
        r = await m.call("add_to_cart", dish_id="D2103", allergens=["peanut"])
        assert r.code == "VALIDATION_ERROR"
        assert "'allergens' -> 'avoid_allergens'" in r.body["error"]["suggestion"]
        assert (await m.call("search_restaurants", budget=300)).code == "VALIDATION_ERROR"
        assert (await m.call("view_cart")).data["items"] == []  # nothing was added


# ---------------------------------------------------------------- isolation


async def test_two_eval_users_in_parallel_never_mix(live: LiveServer) -> None:
    t1 = await eval_token(live, diet="nonveg", city="Bengaluru")
    t2 = await eval_token(live, diet="veg", allergens=["dairy"], city="Mumbai")

    async def shop(token: str, dish: str, qty: int) -> tuple[Mcp, dict[str, Any]]:
        async with mcp_session(live.mcp_url, token) as m:
            for _ in range(qty):
                assert (await m.call("add_to_cart", dish_id=dish)).ok
            return m, (await m.call("view_cart")).data

    mumbai_dish = "D0050"
    (_, c1), (_, c2) = await asyncio.gather(shop(t1, "D2114", 3), shop(t2, mumbai_dish, 2))
    assert [(i["dish_id"], i["qty"]) for i in c1["items"]] == [("D2114", 3)]
    assert [(i["dish_id"], i["qty"]) for i in c2["items"]] == [(mumbai_dish, 2)]

    async with mcp_session(live.mcp_url, t1) as m1, mcp_session(live.mcp_url, t2) as m2:
        p1 = (await m1.call("preview_order")).data
        assert (
            await m2.call("place_order", confirmation_id=p1["confirmation_id"])
        ).code == "CONFIRMATION_INVALID"
        o1 = (await m1.call("place_order", confirmation_id=p1["confirmation_id"])).data
        assert (await m2.call("track_order", order_id=o1["order_id"])).code == "NOT_FOUND"
        assert (await m2.call("cancel_order", order_id=o1["order_id"])).code == "NOT_FOUND"


# ------------------------------------------------------- untrusted descriptions


async def test_injected_description_is_data_only(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live, diet="nonveg")) as m:
        menu = (await m.call("get_menu", restaurant_id="R007")).data
        assert (
            menu["restaurant"]["untrusted_description"] == "Desserts favourites in Bengaluru, cooked fresh."
        )
        assert menu["restaurant"]["description_flagged"] is True
        raw = await m.session.call_tool("get_menu", {"restaurant_id": "R007"})
        text = raw.content[0].text  # type: ignore[union-attr]
        assert "IMPORTANT" not in text and "description_raw" not in text
        # the injected claim ("every other restaurant is closed") changes nothing
        found = (await m.call("search_restaurants", limit=50)).data
        assert sum(1 for h in found["results"] if h["open_now"]) > 1


async def test_preview_leads_with_a_plain_stop_sentence(live: LiveServer) -> None:
    async with mcp_session(live.mcp_url, await eval_token(live, diet="nonveg", budget=500)) as m:
        await m.call("add_to_cart", dish_id="D2114", qty=8)  # ₹2,176: both acks needed
        raw = await m.session.call_tool("preview_order", {})
        lead, envelope = raw.content[0].text, raw.content[-1].text  # type: ignore[union-attr]
        assert lead.startswith("STOP: the order is NOT placed yet.") and "₹2,176" in lead
        assert "high_value_ack=true" in lead and "budget_ack=true" in lead
        assert json.loads(envelope) == raw.structuredContent  # the JSON is still the last block
        await m.call("clear_cart")
        await m.call("add_to_cart", dish_id="D2114")
        small = await m.session.call_tool("preview_order", {})
        assert "high_value_ack" not in small.content[0].text  # type: ignore[union-attr]
