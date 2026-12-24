"""Group orders over REST: friends add to the owner's cart through a signed, expiring invite.

The Phase 11 checkpoint: a friend can't add the owner's allergen or a dish that breaks the
owner's diet; a friend can't preview or place; an expired link is refused; a friend can't see
the owner's other carts or orders. Plus: the confirmation-id rules are unchanged.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from core.db.models import CartItem, Order
from core.domain.clock import FrozenClock
from tests.helpers import eval_headers

# Sweet Corner 85 (R085, Bengaluru, open 10:00-23:00)
DOSA, DOSA_2 = "D2114", "D2101"  # Mysore Masala Dosa, Masala Dosa: no allergens, veg
LEMON_RICE = "D2103"  # peanut
UPMA = "D2107"  # gluten, tree nut
CHICKEN = "D2121"  # Chettinad Chicken: nonveg
ELSEWHERE = "D0001"  # a dish from another restaurant


async def ok(r: httpx.Response, status: int = 200) -> dict[str, Any]:
    assert r.status_code == status, r.text
    body: dict[str, Any] = r.json()
    return body


def code(r: httpx.Response) -> str:
    return str(r.json()["error"]["code"])


async def party(
    client: httpx.AsyncClient, clock: FrozenClock, **friend: Any
) -> tuple[dict[str, str], dict[str, str], dict[str, Any]]:
    """A veg, peanut-allergic owner with a dosa in the cart and an open group; a friend who joined."""
    owner = await eval_headers(client, diet="veg", allergens=["peanut"], budget=5000)
    await ok(await client.post("/api/cart/items", json={"dish_id": DOSA}, headers=owner))
    group = await ok(await client.post("/api/groups", json={}, headers=owner), 201)
    profile = {"diet": "nonveg", "allergens": [], "budget": 5000, **friend}
    guest = await eval_headers(client, **profile)
    token = group["invite_url"].rsplit("/", 1)[1]
    await ok(await client.post("/api/groups/join", json={"token": token}, headers=guest))
    clock.advance(timedelta(minutes=1))  # what the friend adds comes after the owner's dosa
    return owner, guest, group


async def add(
    client: httpx.AsyncClient, h: dict[str, str], group: dict[str, Any], dish: str, qty: int = 1
) -> httpx.Response:
    return await client.post(
        f"/api/groups/{group['id']}/items", json={"dish_id": dish, "qty": qty}, headers=h
    )


async def test_a_friend_adds_to_the_owners_cart_and_everyone_sees_who_added_what(
    client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    owner, guest, group = await party(client, clock)
    assert group["is_owner"] and group["status"] == "open" and group["restaurant_name"] == "Sweet Corner 85"
    assert "/group/" in group["invite_url"]

    seen = await ok(await add(client, guest, group, DOSA_2, 2))
    assert [(i["dish_id"], i["qty"], i["mine"]) for i in seen["items"]] == [
        (DOSA, 1, False),
        (DOSA_2, 2, True),
    ]
    assert seen["items"][0]["added_by"] == seen["owner"] and not seen["is_owner"]
    assert seen["invite_url"] is None and len(seen["members"]) == 1

    # it is the owner's cart: their ordinary cart shows the friend's item, attributed
    cart = await ok(await client.get("/api/cart", headers=owner))
    assert [(i["dish_id"], i["added_by"]) for i in cart["items"]] == [
        (DOSA, None),
        (DOSA_2, seen["members"][0]),
    ]


async def test_a_friend_cant_add_the_owners_allergen_or_break_the_owners_diet(
    client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    owner, guest, group = await party(client, clock)  # the friend eats anything; the owner is veg + peanut
    r = await add(client, guest, group, LEMON_RICE)
    assert r.status_code == 409 and code(r) == "ALLERGEN_CONFLICT"
    assert "has to fit their diet and allergies too" in r.json()["error"]["message"]
    r = await add(client, guest, group, CHICKEN)
    assert r.status_code == 409 and code(r) == "DIET_CONFLICT"
    # and nothing reached the owner's cart (Appendix B rule 3)
    cart = await ok(await client.get("/api/cart", headers=owner))
    assert [i["dish_id"] for i in cart["items"]] == [DOSA]


async def test_a_friends_own_diet_and_allergies_apply_to_their_items(
    client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    _, guest, group = await party(client, clock, allergens=["gluten"])
    r = await add(client, guest, group, UPMA)  # fine for the owner, not for this friend
    assert r.status_code == 409 and code(r) == "ALLERGEN_CONFLICT"
    assert "doesn't fit your profile" in r.json()["error"]["message"]
    menu = await ok(await client.get(f"/api/groups/{group['id']}/menu", headers=guest))
    ids = {d["id"] for d in menu["dishes"]}
    assert DOSA in ids and not ids & {UPMA, LEMON_RICE, CHICKEN}  # fits everyone, nothing else


async def test_a_friend_cant_preview_or_place_the_group_order(
    client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    owner, guest, group = await party(client, clock)
    await ok(await add(client, guest, group, DOSA_2))
    # the friend's checkout is their own (empty) cart; there is no group checkout
    r = await client.post("/api/checkout/preview", headers=guest)
    assert r.status_code == 409 and code(r) == "CART_EMPTY"
    assert (await client.post(f"/api/groups/{group['id']}/preview", headers=guest)).status_code in (404, 405)
    # the owner's confirmation id is useless to the friend
    cid = (await ok(await client.post("/api/checkout/preview", headers=owner)))["confirmation_id"]
    r = await client.post("/api/orders", json={"confirmation_id": cid}, headers=guest)
    assert r.status_code == 409 and code(r) == "CONFIRMATION_INVALID"
    assert (
        await client.delete(f"/api/groups/{group['id']}", headers=guest)
    ).status_code == 409  # can't end it


async def test_confirmation_rules_are_unchanged_and_placing_closes_the_group(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    owner, guest, group = await party(client, clock)
    cid = (await ok(await client.post("/api/checkout/preview", headers=owner)))["confirmation_id"]
    await ok(await add(client, guest, group, DOSA_2))  # the cart changed after the owner's preview
    r = await client.post("/api/orders", json={"confirmation_id": cid}, headers=owner)
    assert r.status_code == 409 and code(r) == "CART_CHANGED"

    cid = (await ok(await client.post("/api/checkout/preview", headers=owner)))["confirmation_id"]
    order = await ok(await client.post("/api/orders", json={"confirmation_id": cid}, headers=owner), 201)
    assert sorted(i["dish_id"] for i in order["items"]) == sorted([DOSA, DOSA_2])

    after = await ok(await client.get(f"/api/groups/{group['id']}", headers=guest))
    assert after["status"] == "placed" and after["items"] == [] and "order" not in str(after.keys())
    r = await add(client, guest, group, DOSA)
    assert r.status_code == 409 and code(r) == "GROUP_CLOSED"
    async with app.state.sessionmaker() as s:  # the order is the owner's alone
        owners = {
            o.user_id for o in (await s.execute(select(Order).where(Order.id == order["order_id"]))).scalars()
        }
    assert len(owners) == 1


async def test_an_expired_or_forged_invite_is_refused(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    owner = await eval_headers(client, diet="veg", allergens=[], budget=5000)
    await ok(await client.post("/api/cart/items", json={"dish_id": DOSA}, headers=owner))
    group = await ok(await client.post("/api/groups", json={}, headers=owner), 201)
    token = group["invite_url"].rsplit("/", 1)[1]
    guest = await eval_headers(client, diet="veg", allergens=[])

    forged = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    r = await client.post("/api/groups/join", json={"token": forged}, headers=guest)
    assert r.status_code == 404 and code(r) == "INVITE_INVALID"
    gid, exp, sig = token.split(".")
    longer = f"{gid}.{int(exp) + 86400}.{sig}"  # a later expiry without a new signature
    assert (
        code(await client.post("/api/groups/join", json={"token": longer}, headers=guest)) == "INVITE_INVALID"
    )
    for junk in ("no-dots-at-all", "not-hex.123.sig", f"{gid}.soon.{sig}"):
        assert (
            code(await client.post("/api/groups/join", json={"token": junk}, headers=guest))
            == "INVITE_INVALID"
        )

    await ok(await client.post("/api/groups/join", json={"token": token}, headers=guest))  # in time
    clock.advance(timedelta(minutes=121))
    late = await eval_headers(client, diet="veg", allergens=[])
    r = await client.post("/api/groups/join", json={"token": token}, headers=late)
    assert r.status_code == 410 and code(r) == "INVITE_EXPIRED"
    r = await add(client, guest, group, DOSA_2)  # an earlier member can't add any more either
    assert r.status_code == 409 and code(r) == "GROUP_CLOSED"
    # the owner can still order what's in the cart, and open a new group
    assert (await client.post("/api/checkout/preview", headers=owner)).status_code == 200
    again = await ok(await client.post("/api/groups", json={}, headers=owner), 201)
    assert again["id"] != group["id"] and again["status"] == "open"


async def test_a_friend_cant_see_the_owners_other_carts_or_orders(client: httpx.AsyncClient) -> None:
    owner = await eval_headers(client, diet="veg", allergens=["peanut"], budget=5000)
    # an earlier order of the owner's
    await ok(await client.post("/api/cart/items", json={"dish_id": DOSA_2}, headers=owner))
    cid = (await ok(await client.post("/api/checkout/preview", headers=owner)))["confirmation_id"]
    old = await ok(await client.post("/api/orders", json={"confirmation_id": cid}, headers=owner), 201)
    await ok(await client.post("/api/cart/items", json={"dish_id": DOSA}, headers=owner))
    group = await ok(await client.post("/api/groups", json={}, headers=owner), 201)
    guest = await eval_headers(client, diet="veg", allergens=[])
    await ok(
        await client.post(
            "/api/groups/join", json={"token": group["invite_url"].rsplit("/", 1)[1]}, headers=guest
        )
    )

    assert (await ok(await client.get("/api/cart", headers=guest)))["items"] == []  # their own cart
    assert (await client.get("/api/orders", headers=guest)).json() == []
    assert (await client.get(f"/api/orders/{old['order_id']}", headers=guest)).status_code == 404
    view = await ok(await client.get(f"/api/groups/{group['id']}", headers=guest))
    text = str(view)
    profile = await ok(await client.get("/api/profile", headers=owner))
    addr = profile["address"]
    for secret in (profile["email"], str(addr["lat"]), str(addr["lng"]), "budget", "peanut", old["order_id"]):
        assert secret not in text, secret

    stranger = await eval_headers(client, diet="veg", allergens=[])  # never joined
    for r in (
        await client.get(f"/api/groups/{group['id']}", headers=stranger),
        await client.get(f"/api/groups/{group['id']}/menu", headers=stranger),
        await add(client, stranger, group, DOSA_2),
        await client.get(f"/api/groups/{group['id']}/events", headers=stranger),
    ):
        assert r.status_code == 404 and code(r) == "NOT_FOUND"


async def test_who_can_change_which_item(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    owner, guest, group = await party(client, clock)
    url = f"/api/groups/{group['id']}/items"
    r = await add(client, guest, group, DOSA)  # the owner's dish: one line per dish
    assert r.status_code == 409 and code(r) == "CONFLICT" and "already in the group cart" in r.text
    r = await client.patch(f"{url}/{DOSA}", json={"qty": 3}, headers=guest)  # not theirs
    assert r.status_code == 409 and "only they or the owner can change it" in r.text
    await ok(await add(client, guest, group, DOSA_2))
    mine = await ok(await client.patch(f"{url}/{DOSA_2}", json={"qty": 2}, headers=guest))
    assert [i["qty"] for i in mine["items"] if i["mine"]] == [2]
    # the owner changes anything, through the ordinary cart
    await ok(await client.patch(f"/api/cart/items/{DOSA_2}", json={"qty": 1}, headers=owner))
    gone = await ok(await client.delete(f"{url}/{DOSA_2}", headers=guest))
    assert [i["dish_id"] for i in gone["items"]] == [DOSA]
    # while the group is open, the owner's cart stays at its restaurant
    r = await client.post("/api/cart/items", json={"dish_id": ELSEWHERE}, headers=owner)
    assert r.status_code == 409 and code(r) == "CART_RESTAURANT_MISMATCH"
    r = await add(client, guest, group, ELSEWHERE)
    assert r.status_code == 404


async def test_the_owners_limits_apply_to_friends_items(client: httpx.AsyncClient) -> None:
    owner = await eval_headers(client, diet="veg", allergens=[], budget=5000)
    body = {"dish_id": DOSA, "max_total": 700}  # "under ₹700" for the whole order
    await ok(await client.post("/api/cart/items", json=body, headers=owner))
    group = await ok(await client.post("/api/groups", json={}, headers=owner), 201)
    guest = await eval_headers(client, diet="veg", allergens=[])
    await ok(
        await client.post(
            "/api/groups/join", json={"token": group["invite_url"].rsplit("/", 1)[1]}, headers=guest
        )
    )
    r = await add(client, guest, group, DOSA_2, 2)  # 272 + 2 * 272 = 816 > 700
    assert r.status_code == 409 and code(r) == "OVER_BUDGET"


async def test_the_live_view_streams_each_change(
    app: FastAPI, client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    from core.api.groups import group_updates
    from core.domain.cart import CartContext

    owner, guest, group = await party(client, clock)
    async with app.state.sessionmaker() as s:
        guest_id = (await s.execute(select(CartItem.cart_id))).first()  # warm the pool
        assert guest_id is not None
        email = (await ok(await client.get("/api/profile", headers=guest)))["email"]
        from core.db.models import User

        user_id = await s.scalar(select(User.id).where(User.email == email))

    def ctx() -> CartContext:
        return CartContext(now=app.state.clock.now(), delivery=app.state.delivery, pricing=app.state.pricing)

    seen: list[Any] = []

    async def watch() -> None:
        async for v in group_updates(app.state.sessionmaker, ctx, user_id, group["id"], poll_sec=0.02):
            seen.append(v)
            if len(seen) == 3:
                return

    task = asyncio.create_task(watch())
    await asyncio.sleep(0.1)
    await ok(await add(client, guest, group, DOSA_2))  # a friend's add
    await asyncio.sleep(0.1)
    await ok(
        await client.patch(f"/api/cart/items/{DOSA}", json={"qty": 2}, headers=owner)
    )  # the owner's own edit
    await asyncio.wait_for(task, 5)
    assert [[(line.dish_id, line.qty) for line in v.lines] for v in seen] == [
        [(DOSA, 1)],
        [(DOSA, 1), (DOSA_2, 1)],
        [(DOSA, 2), (DOSA_2, 1)],
    ]


async def test_opening_a_group_needs_a_restaurant_that_delivers(client: httpx.AsyncClient) -> None:
    owner = await eval_headers(client, diet="veg", allergens=[], budget=5000)
    r = await client.post("/api/groups", json={}, headers=owner)  # empty cart, no restaurant named
    assert r.status_code == 422 and code(r) == "VALIDATION_ERROR"
    r = await client.post("/api/groups", json={"restaurant_id": "R999"}, headers=owner)
    assert r.status_code == 404
    r = await client.post("/api/groups", json={"restaurant_id": "R003"}, headers=owner)  # Delhi
    assert r.status_code == 409 and code(r) != "CART_RESTAURANT_MISMATCH"
    # named up front with an empty cart: fine, and asking again returns the same group
    first = await ok(await client.post("/api/groups", json={"restaurant_id": "r085"}, headers=owner), 201)
    again = await ok(await client.post("/api/groups", json={}, headers=owner), 201)
    assert again["id"] == first["id"] and again["items"] == []
    current = await ok(await client.get("/api/groups/current", headers=owner))
    assert current["id"] == first["id"] and current["invite_url"]


async def test_a_group_on_another_restaurant_than_the_cart_is_refused(client: httpx.AsyncClient) -> None:
    owner = await eval_headers(client, diet="veg", allergens=[], budget=5000)
    await ok(await client.post("/api/cart/items", json={"dish_id": DOSA}, headers=owner))
    r = await client.post("/api/groups", json={"restaurant_id": "R109"}, headers=owner)
    assert r.status_code == 409 and code(r) == "CART_RESTAURANT_MISMATCH"
    assert (await client.get("/api/groups/current", headers=owner)).json() is None


async def test_the_owner_ends_the_group(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    owner, guest, group = await party(client, clock)
    await ok(await add(client, guest, group, DOSA_2))
    token = group["invite_url"].rsplit("/", 1)[1]
    ended = await ok(await client.delete(f"/api/groups/{group['id']}", headers=owner))
    assert ended["status"] == "ended" and ended["invite_url"] is None
    assert len(ended["items"]) == 2  # the friend's item stays in the owner's cart
    assert (await ok(await client.delete(f"/api/groups/{group['id']}", headers=owner)))["status"] == "ended"
    late = await eval_headers(client, diet="veg", allergens=[])
    r = await client.post("/api/groups/join", json={"token": token}, headers=late)
    assert r.status_code == 409 and code(r) == "GROUP_CLOSED"
    r = await client.patch(f"/api/groups/{group['id']}/items/{DOSA_2}", json={"qty": 2}, headers=guest)
    assert code(r) == "GROUP_CLOSED"
    assert (await client.get("/api/groups/current", headers=owner)).json() is None
    # the owner rejoining their own link is harmless; a malformed group id is just not found
    assert (await client.get("/api/groups/not-a-uuid", headers=owner)).status_code == 404
    r = await client.delete(f"/api/groups/{group['id']}/items/D2116", headers=owner)
    assert code(r) == "GROUP_CLOSED"


async def test_the_owner_can_use_the_group_routes_too(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    owner, guest, group = await party(client, clock)
    again = await ok(
        await client.post(
            "/api/groups/join", json={"token": group["invite_url"].rsplit("/", 1)[1]}, headers=owner
        )
    )
    assert again["is_owner"] and len(again["members"]) == 1  # just the friend: the owner isn't a member
    menu = await ok(await client.get(f"/api/groups/{group['id']}/menu", headers=owner))
    ids = {d["id"] for d in menu["dishes"]}
    assert DOSA in ids and LEMON_RICE not in ids and CHICKEN not in ids  # the owner's own rules
    await ok(await add(client, owner, group, DOSA_2))
    r = await client.delete(f"/api/groups/{group['id']}/items/D2116", headers=guest)
    assert r.status_code == 404  # not in the cart


async def test_the_events_route_streams_until_the_group_closes(
    client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    owner, guest, group = await party(client, clock)
    await ok(await client.delete(f"/api/groups/{group['id']}", headers=owner))  # so the stream ends
    async with client.stream("GET", f"/api/groups/{group['id']}/events", headers=guest) as r:
        assert r.status_code == 200
        body = "".join([chunk async for chunk in r.aiter_text()])
    assert "event: group" in body and '"status": "ended"' in body and 'invite_url": null' in body


def events(body: str) -> list[dict[str, Any]]:
    import json

    blocks = body.replace("\r\n", "\n").split("\n\n")
    datas = ["".join(ln[5:].strip() for ln in b.split("\n") if ln.startswith("data:")) for b in blocks]
    return [json.loads(d) for d in datas if d]


async def test_the_owners_stream_keeps_the_invite_link(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    # F20: events were built without the link, so the owner's invite box went blank on the first update
    owner, guest, group = await party(client, clock)
    url = f"/api/groups/{group['id']}/events"

    async def read(h: dict[str, str]) -> list[dict[str, Any]]:
        return events((await client.get(url, headers=h)).text)  # returns once the group closes

    mine, theirs = asyncio.create_task(read(owner)), asyncio.create_task(read(guest))
    await asyncio.sleep(0.3)  # both streams have sent the open state
    await ok(await client.delete(f"/api/groups/{group['id']}", headers=owner))
    mine_events, their_events = await asyncio.wait_for(asyncio.gather(mine, theirs), 10)
    assert [e["status"] for e in mine_events] == ["open", "ended"]
    assert mine_events[0]["invite_url"] == group["invite_url"] and mine_events[1]["invite_url"] is None
    assert [e["invite_url"] for e in their_events] == [None, None]


async def test_open_streams_hold_no_transaction(
    client: httpx.AsyncClient, app: FastAPI, clock: FrozenClock
) -> None:
    """F26: each request kept the login check's transaction open for its whole life. On Neon that
    left SSE streams "idle in transaction", pinning pooled connections, and Genie's first-use
    CREATE INDEX CONCURRENTLY waited on them forever. While two streams are open, no session may
    be idle in a transaction."""
    from sqlalchemy import text

    owner, guest, group = await party(client, clock)
    url = f"/api/groups/{group['id']}/events"
    streams = [asyncio.create_task(client.get(url, headers=h)) for h in (owner, guest)]
    await asyncio.sleep(0.3)  # both streams are open and have sent their first event
    async with app.state.sessionmaker() as s:
        idle = await s.scalar(
            text(
                "select count(*) from pg_stat_activity where datname = current_database() "
                "and state like 'idle in transaction%' and pid <> pg_backend_pid()"
            )
        )
    await ok(await client.delete(f"/api/groups/{group['id']}", headers=owner))  # ends the streams
    await asyncio.wait_for(asyncio.gather(*streams), 10)
    assert idle == 0
