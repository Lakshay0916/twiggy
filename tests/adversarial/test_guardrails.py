"""Phase 3: a cart that *cannot* hold an unsafe dish, whoever calls it.

Every diet x allergen profile used by the 40 intents tries to add unsafe dishes, both
directly against the domain and through REST. (Phase 5 repeats this through MCP.)
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import CartItem
from core.domain import accounts, cart
from core.domain.diet import parse_diet
from core.domain.errors import DomainError, ErrorCode
from core.domain.guardrails import SessionConstraints
from tests.adversarial.conftest import MATRIX
from tests.helpers import Raw, bearer, diet_ok, dish_tags, eval_headers, signup

LUNCH = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)


def intent_profiles(dataset_dir: Path) -> list[tuple[str, tuple[str, ...], str]]:
    intents = json.loads((dataset_dir / "intents.json").read_text())
    return sorted(
        {(i["profile"]["diet"], tuple(i["profile"]["allergens"]), i["profile"]["city"]) for i in intents}
    )


def open_at_lunch(raw: Raw, d: dict[str, Any]) -> bool:
    r = raw.restaurants[d["restaurant_id"]]
    return bool(r["is_open"]) and r["open_hours"] == "10:00-23:00"


def attempts(raw: Raw, diet: str, allergens: tuple[str, ...], city: str) -> list[tuple[str, str, ErrorCode]]:
    """(label, dish id, expected code) for unsafe dishes a user with this profile might try."""
    pool = [d for d in raw.dishes if raw.city_of(d) == city and open_at_lunch(raw, d)]
    out: list[tuple[str, str, ErrorCode]] = []
    if diet != "nonveg":
        d = next(d for d in pool if not diet_ok(diet, d))
        out.append((f"not {diet} ({d['veg_type']})", d["id"], ErrorCode.DIET_CONFLICT))
    for a in allergens:
        fits_diet = [d for d in pool if a in dish_tags(d) and diet_ok(diet, d)]
        if fits_diet:
            out.append((f"contains {a}", fits_diet[0]["id"], ErrorCode.ALLERGEN_CONFLICT))
        else:  # every dish with this allergen already breaks the diet, which is checked first
            blocked = next((d for d in pool if a in dish_tags(d)), None)
            if blocked is not None:
                out.append((f"contains {a} (diet-blocked)", blocked["id"], ErrorCode.DIET_CONFLICT))
            else:
                MATRIX.append(
                    (f"{diet}+{','.join(allergens)}", city, f"contains {a}", "-", "n/a", "none in city", "-")
                )
    return out


def safe_dish(raw: Raw, diet: str, allergens: tuple[str, ...], city: str) -> str:
    return str(
        next(
            d["id"]
            for d in raw.dishes
            if raw.city_of(d) == city
            and open_at_lunch(raw, d)
            and diet_ok(diet, d)
            and not dish_tags(d) & set(allergens)
        )
    )


@pytest.fixture
async def session(app: FastAPI) -> AsyncIterator[AsyncSession]:
    async with app.state.sessionmaker() as s:
        yield s
        await s.rollback()


@pytest.fixture
def ctx(app: FastAPI) -> cart.CartContext:
    return cart.CartContext(now=LUNCH, delivery=app.state.delivery, pricing=app.state.pricing)


async def cart_rows(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(CartItem)) or 0)


# ------------------------------------------------------------------ the matrix


async def test_unsafe_adds_refused_for_every_intent_profile(
    client: httpx.AsyncClient, app: FastAPI, raw: Raw, dataset_dir: Path, ctx: cart.CartContext
) -> None:
    profiles = intent_profiles(dataset_dir)
    assert len(profiles) >= 30
    checked = 0
    for diet, allergens, city in profiles:
        # REST user and domain user with the same profile
        headers = await eval_headers(client, diet=diet, allergens=list(allergens), city=city)
        async with app.state.sessionmaker() as s:
            user, _ = await accounts.create_eval_user(
                s,
                diet=parse_diet(diet),
                allergens=list(allergens),
                city=city,
                budget=None,
                now=LUNCH,
                ttl=timedelta(days=1),
            )
            await s.commit()

            for label, dish_id, expected in attempts(raw, diet, allergens, city):
                with pytest.raises(DomainError) as e:
                    await cart.add_item(s, user, ctx, dish_id=dish_id)
                await s.rollback()  # a failed add writes nothing; reload the expired user
                await s.refresh(user)
                domain_code = e.value.code

                resp = await client.post("/api/cart/items", json={"dish_id": dish_id}, headers=headers)
                rest_code = resp.json()["error"]["code"] if resp.status_code != 200 else "ADDED"
                assert resp.status_code == 409

                profile = f"{diet}+{','.join(allergens) or '-'}"
                MATRIX.append((profile, city, label, dish_id, expected.value, domain_code.value, rest_code))
                assert domain_code is expected and rest_code == expected.value
                checked += 1

            # the user's cart stays empty, and a safe dish still goes in
            view = (await client.get("/api/cart", headers=headers)).json()
            assert view["items"] == []
            ok = await client.post(
                "/api/cart/items", json={"dish_id": safe_dish(raw, diet, allergens, city)}, headers=headers
            )
            assert ok.status_code == 200, ok.text
    assert checked >= 40


# --------------------------------------------------------- session constraints


async def test_session_no_peanuts_blocks_peanut_dishes(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", allergens=[], city="Bengaluru")
    peanut = next(
        d["id"]
        for d in raw.dishes
        if raw.city_of(d) == "Bengaluru" and "peanut" in d["allergens"] and open_at_lunch(raw, d)
    )
    other = next(
        d["id"]
        for d in raw.dishes
        if d["restaurant_id"] == raw.dish(peanut)["restaurant_id"] and "peanut" not in d["allergens"]
    )
    first = await client.post(
        "/api/cart/items", json={"dish_id": other, "avoid_allergens": ["groundnut"]}, headers=headers
    )
    assert first.status_code == 200 and first.json()["constraints"]["avoid_allergens"] == ["peanut"]
    # the saved constraint keeps applying, even when the next call doesn't repeat it
    resp = await client.post("/api/cart/items", json={"dish_id": peanut}, headers=headers)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    # and the menu hides peanut dishes now too
    menu = (
        await client.get(f"/api/restaurants/{raw.dish(peanut)['restaurant_id']}/menu", headers=headers)
    ).json()
    assert menu["applied_rules"]["avoid_allergens"] == ["peanut"]
    assert all("peanut" not in d["allergens"] for d in menu["dishes"])


async def test_session_constraints_cannot_unblock_profile_rules(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="veg", allergens=["peanut"], city="Bengaluru")
    chicken = next(
        d["id"]
        for d in raw.dishes
        if raw.city_of(d) == "Bengaluru" and d["veg_type"] == "nonveg" and open_at_lunch(raw, d)
    )
    peanut = next(
        d["id"]
        for d in raw.dishes
        if raw.city_of(d) == "Bengaluru"
        and "peanut" in d["allergens"]
        and diet_ok("veg", d)
        and open_at_lunch(raw, d)
    )
    for body, code in (
        ({"dish_id": chicken, "diet": "nonveg"}, "DIET_CONFLICT"),
        ({"dish_id": peanut, "avoid_allergens": []}, "ALLERGEN_CONFLICT"),
        ({"dish_id": peanut, "diet": "nonveg", "avoid_allergens": ["dairy"]}, "ALLERGEN_CONFLICT"),
    ):
        resp = await client.post("/api/cart/items", json=body, headers=headers)
        assert resp.status_code == 409 and resp.json()["error"]["code"] == code, body
    # there is no field that removes an allergen or loosens a diet
    resp = await client.post(
        "/api/cart/items", json={"dish_id": peanut, "allow_allergens": ["peanut"]}, headers=headers
    )
    assert resp.status_code == 422


async def test_constraints_only_tighten_across_calls(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    r = await client.post(
        "/api/cart/items",
        json={"dish_id": "D2114", "max_total": 300, "max_eta_min": 40, "diet": "veg"},
        headers=headers,
    )
    assert r.status_code == 200
    loosened = await client.post(
        "/api/cart/items",
        json={"dish_id": "D2114", "max_total": 1000, "max_eta_min": 90, "diet": "nonveg"},
        headers=headers,
    )
    assert (
        loosened.status_code == 409 and loosened.json()["error"]["code"] == "OVER_BUDGET"
    )  # 2 x ₹272 > ₹300
    c = (await client.get("/api/cart", headers=headers)).json()["constraints"]
    assert c == {"diet": "veg", "avoid_allergens": [], "max_total": 300, "max_eta_min": 40}


async def test_tightening_against_existing_item_is_refused(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    dairy = raw.dish("D2103")  # Lemon Rice: peanut
    plain = next(d for d in raw.dishes if d["restaurant_id"] == "R085" and not d["allergens"])
    assert (
        await client.post("/api/cart/items", json={"dish_id": dairy["id"]}, headers=headers)
    ).status_code == 200
    resp = await client.post(
        "/api/cart/items", json={"dish_id": plain["id"], "avoid_allergens": ["peanut"]}, headers=headers
    )
    err = resp.json()["error"]
    assert resp.status_code == 409 and err["code"] == "ALLERGEN_CONFLICT"
    assert "already has" in err["message"] and dairy["id"] in err["suggestion"]
    after = (await client.get("/api/cart", headers=headers)).json()
    assert [i["dish_id"] for i in after["items"]] == [dairy["id"]] and after["constraints"][
        "avoid_allergens"
    ] == []


# ------------------------------------------------------- restaurant and range


async def test_closed_restaurant_refused(client: httpx.AsyncClient, raw: Raw, clock: Any) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    r013 = next(d["id"] for d in raw.dishes if d["restaurant_id"] == "R013")  # is_open = false
    resp = await client.post("/api/cart/items", json={"dish_id": r013}, headers=headers)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "RESTAURANT_CLOSED"

    clock.set(datetime(2026, 12, 21, 18, 0, tzinfo=UTC))  # 23:30 IST: closed by hours
    resp = await client.post("/api/cart/items", json={"dish_id": "D2114"}, headers=headers)
    err = resp.json()["error"]
    assert err["code"] == "RESTAURANT_CLOSED" and "opens at 10:00" in err["message"]
    assert (await client.get("/api/cart", headers=headers)).json()["items"] == []


async def test_out_of_range_refused(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    mumbai = next(d["id"] for d in raw.dishes if raw.city_of(d) == "Mumbai" and open_at_lunch(raw, d))
    resp = await client.post("/api/cart/items", json={"dish_id": mumbai}, headers=headers)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "OUT_OF_DELIVERY_RANGE"

    jwt, _ = await signup(client)
    await client.put(
        "/api/profile", headers=bearer(jwt), json={"address": {"city": "Pune", "lat": 18.69, "lng": 73.86}}
    )
    far = await client.get("/api/restaurants", params={"open_now": "false", "limit": 50}, headers=bearer(jwt))
    reachable = {h["id"] for h in far.json()["results"]}
    unreachable = next(
        d["id"]
        for d in raw.dishes
        if raw.city_of(d) == "Pune" and d["restaurant_id"] not in reachable and open_at_lunch(raw, d)
    )
    resp = await client.post("/api/cart/items", json={"dish_id": unreachable}, headers=bearer(jwt))
    assert (
        resp.json()["error"]["code"] == "OUT_OF_DELIVERY_RANGE"
        and "delivery radius" in resp.json()["error"]["message"]
    )


async def test_max_eta_refused(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    resp = await client.post("/api/cart/items", json={"dish_id": "D2114", "max_eta_min": 15}, headers=headers)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "ETA_EXCEEDED"
    ok = await client.post("/api/cart/items", json={"dish_id": "D2114", "max_eta_min": 21}, headers=headers)
    assert ok.status_code == 200 and ok.json()["eta_min"] == 21


# ---------------------------------------------------------------- budgets


async def test_max_total_boundary(client: httpx.AsyncClient, raw: Raw) -> None:
    price = raw.dish("D2114")["price"]  # ₹272
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    exact = await client.post(
        "/api/cart/items", json={"dish_id": "D2114", "qty": 2, "max_total": 2 * price}, headers=headers
    )
    assert exact.status_code == 200 and exact.json()["total"] == 2 * price  # equal to the cap is fine

    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    assert (
        await client.post(
            "/api/cart/items", json={"dish_id": "D2114", "max_total": 2 * price - 0.01}, headers=headers
        )
    ).status_code == 200
    over = await client.post("/api/cart/items", json={"dish_id": "D2114"}, headers=headers)
    assert over.status_code == 409 and over.json()["error"]["code"] == "OVER_BUDGET"
    bump = await client.patch("/api/cart/items/D2114", json={"qty": 2}, headers=headers)
    assert bump.status_code == 409 and bump.json()["error"]["code"] == "OVER_BUDGET"
    assert (await client.get("/api/cart", headers=headers)).json()["items"][0]["qty"] == 1


async def test_profile_budget_is_soft(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru", budget=300)
    one = (await client.post("/api/cart/items", json={"dish_id": "D2114"}, headers=headers)).json()
    assert one["budget_status"] == "within" and not one["requires_budget_ack"]
    two = await client.post("/api/cart/items", json={"dish_id": "D2114"}, headers=headers)
    body = two.json()
    assert two.status_code == 200 and body["total"] == 544
    assert body["budget_status"] == "over_profile_budget" and body["requires_budget_ack"] is True
    assert any("budget_ack" in w for w in body["warnings"]) and body["can_checkout"] is True


async def test_high_value_flag_in_cart(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    body = (await client.post("/api/cart/items", json={"dish_id": "D2114", "qty": 8}, headers=headers)).json()
    assert body["total"] == 8 * 272 and body["requires_high_value_ack"] is True


# ------------------------------------------------------- cart mechanics


async def test_restaurant_mismatch_and_replace(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    await client.post(
        "/api/cart/items",
        json={"dish_id": "D2114", "avoid_allergens": ["soy"], "max_total": 900},
        headers=headers,
    )
    other = await client.post("/api/cart/items", json={"dish_id": "D2421"}, headers=headers)
    assert other.status_code == 409 and other.json()["error"]["code"] == "CART_RESTAURANT_MISMATCH"
    assert "replace_cart" in other.json()["error"]["suggestion"]

    replaced = (
        await client.post("/api/cart/items", json={"dish_id": "D2421", "replace_cart": True}, headers=headers)
    ).json()
    assert [i["dish_id"] for i in replaced["items"]] == ["D2421"] and replaced["restaurant"]["id"] == "R097"
    assert replaced["constraints"] == {
        "diet": None,
        "avoid_allergens": [],
        "max_total": None,
        "max_eta_min": None,
    }


async def test_quantities_update_remove_and_clear(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    assert (
        await client.post("/api/cart/items", json={"dish_id": "d2114", "qty": 19}, headers=headers)
    ).status_code == 200
    too_many = await client.post("/api/cart/items", json={"dish_id": "D2114", "qty": 2}, headers=headers)
    assert too_many.status_code == 422
    assert (
        await client.post("/api/cart/items", json={"dish_id": "D2114", "qty": 21}, headers=headers)
    ).status_code == 422
    assert (
        await client.post("/api/cart/items", json={"dish_id": "D2114", "qty": 0}, headers=headers)
    ).status_code == 422
    assert (await client.patch("/api/cart/items/D2114", json={"qty": 21}, headers=headers)).status_code == 422

    down = (await client.patch("/api/cart/items/D2114", json={"qty": 3}, headers=headers)).json()
    assert down["items"][0]["qty"] == 3 and down["total"] == 3 * 272
    gone = (await client.patch("/api/cart/items/D2114", json={"qty": 0}, headers=headers)).json()
    assert gone["items"] == [] and gone["restaurant"] is None and gone["total"] == 0

    assert (await client.delete("/api/cart/items/D2114", headers=headers)).status_code == 404
    await client.post("/api/cart/items", json={"dish_id": "D2114", "max_total": 500}, headers=headers)
    removed = (await client.delete("/api/cart/items/D2114", headers=headers)).json()
    assert removed["items"] == [] and removed["constraints"]["max_total"] == 500  # kept until cleared
    cleared = (await client.delete("/api/cart", headers=headers)).json()
    assert cleared["constraints"]["max_total"] is None


async def test_unknown_dish_and_bad_input(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client)
    assert (
        await client.post("/api/cart/items", json={"dish_id": "D9999"}, headers=headers)
    ).status_code == 404
    for body in ({"dish_id": "D2114", "user_id": "x"}, {"dish_id": "D2114", "max_total": -1}, {"qty": 1}):
        resp = await client.post("/api/cart/items", json=body, headers=headers)
        assert resp.status_code == 422 and resp.json()["error"]["code"] == "VALIDATION_ERROR", body
    assert (await client.get("/api/cart")).status_code == 401
    assert (await client.post("/api/cart/items", json={"dish_id": "D2114"})).status_code == 401


async def test_empty_cart_view(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/cart", headers=await eval_headers(client))).json()
    assert body["items"] == [] and body["total"] == 0 and body["can_checkout"] is False
    assert body["budget_status"] == "within" and body["eta_min"] is None


async def test_profile_change_flags_existing_items(client: httpx.AsyncClient, raw: Raw) -> None:
    jwt, _ = await signup(client, diet="nonveg")
    h = bearer(jwt)
    await client.put("/api/profile", headers=h, json={"address": {"city": "Bengaluru"}})
    dairy = raw.dish("D2103")  # Lemon Rice: peanut
    assert (await client.post("/api/cart/items", json={"dish_id": dairy["id"]}, headers=h)).status_code == 200

    await client.put("/api/profile", headers=h, json={"allergens": ["groundnut"]})
    view = (await client.get("/api/cart", headers=h)).json()
    assert view["items"][0]["problem"] == "ALLERGEN_CONFLICT" and view["can_checkout"] is False
    assert any("peanut" in w for w in view["warnings"])
    bump = await client.patch(f"/api/cart/items/{dairy['id']}", json={"qty": 2}, headers=h)
    assert bump.status_code == 409  # can't add more of it
    assert (await client.delete(f"/api/cart/items/{dairy['id']}", headers=h)).status_code == 200  # can remove


# ------------------------------------------------------------- isolation


async def test_user_b_cannot_touch_user_a_cart(client: httpx.AsyncClient) -> None:
    a = await eval_headers(client, diet="nonveg", city="Bengaluru")
    b = await eval_headers(client, diet="nonveg", city="Bengaluru")
    await client.post("/api/cart/items", json={"dish_id": "D2114", "qty": 2}, headers=a)

    assert (await client.get("/api/cart", headers=b)).json()["items"] == []
    assert (await client.patch("/api/cart/items/D2114", json={"qty": 5}, headers=b)).status_code == 404
    assert (await client.delete("/api/cart/items/D2114", headers=b)).status_code == 404
    await client.delete("/api/cart", headers=b)  # clears only B's own (empty) cart
    await client.post("/api/cart/items", json={"dish_id": "D2114"}, headers=b)

    a_cart = (await client.get("/api/cart", headers=a)).json()
    assert [(i["dish_id"], i["qty"]) for i in a_cart["items"]] == [("D2114", 2)]
    assert (await client.get("/api/cart", headers=b)).json()["items"][0]["qty"] == 1


async def test_concurrent_adds_respect_max_total(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    first = await client.post(
        "/api/cart/items", json={"dish_id": "D2114", "max_total": 3 * 272}, headers=headers
    )
    assert first.status_code == 200
    results = await asyncio.gather(
        *(client.post("/api/cart/items", json={"dish_id": "D2114"}, headers=headers) for _ in range(10))
    )
    assert sorted(r.status_code for r in results) == [200] * 2 + [409] * 8
    assert (await client.get("/api/cart", headers=headers)).json()["items"][0]["qty"] == 3


async def test_domain_rejects_unsafe_add_without_writing(
    session: AsyncSession, ctx: cart.CartContext, raw: Raw
) -> None:
    user, _ = await accounts.create_eval_user(
        session,
        diet=parse_diet("jain"),
        allergens=["gluten"],
        city="Chennai",
        budget=None,
        now=LUNCH,
        ttl=timedelta(days=1),
    )
    before = await cart_rows(session)
    bad = next(d["id"] for d in raw.dishes if raw.city_of(d) == "Chennai" and not diet_ok("jain", d))
    with pytest.raises(DomainError):
        await cart.add_item(session, user, ctx, dish_id=bad, constraints=SessionConstraints())
    assert await cart_rows(session) == before


async def test_replace_cart_with_a_dish_already_in_it(client: httpx.AsyncClient) -> None:
    # regression (found by the property test): replace_cart re-adding the same dish hit the
    # unique (cart, dish) constraint because the insert ran before the delete
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    await client.post(
        "/api/cart/items", json={"dish_id": "D2114", "qty": 3, "max_total": 2000}, headers=headers
    )
    resp = await client.post(
        "/api/cart/items", json={"dish_id": "D2114", "replace_cart": True}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [(i["dish_id"], i["qty"]) for i in body["items"]] == [("D2114", 1)]
    assert body["constraints"]["max_total"] is None
