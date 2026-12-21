"""M2 (part 1): search filters, ETA, delivery radius, opening hours and menus.

Dish-level filters are checked against an *independent oracle* computed straight from the
raw dataset JSON (no project code), so a bug in a shared helper can't hide on both sides.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.domain.clock import FrozenClock
from tests.helpers import bearer, eval_headers, signup

INJECTED = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}

# ---------------------------------------------------------------------- oracle


@dataclass(frozen=True)
class Raw:
    restaurants: dict[str, dict[str, Any]]
    dishes: list[dict[str, Any]]


@pytest.fixture(scope="module")
def raw(dataset_dir: Path) -> Raw:
    rs = json.loads((dataset_dir / "restaurants.json").read_text())
    ds = json.loads((dataset_dir / "dishes.json").read_text())
    return Raw({r["id"]: r for r in rs}, ds)


def _haversine(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


def _centroid(raw: Raw, city: str) -> tuple[float, float]:
    rs = [r for r in raw.restaurants.values() if r["city"] == city]
    return sum(r["lat"] for r in rs) / len(rs), sum(r["lng"] for r in rs) / len(rs)


def _diet_ok(diet: str, d: dict[str, Any]) -> bool:
    egg = d["veg_type"] == "egg" or "egg" in d["allergens"]
    return {
        "nonveg": True,
        "eggetarian": d["veg_type"] in ("veg", "egg"),
        "veg": d["veg_type"] == "veg" and not egg,
        "jain": d["veg_type"] == "veg" and d["jain_friendly"] and not egg,
    }[diet]


def oracle(
    raw: Raw,
    city: str,
    *,
    diet: str,
    avoid: set[str],
    at: tuple[float, float] | None = None,
    open_ids: set[str] | None = None,
    max_price: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    max_eta: int | None = None,
) -> dict[str, tuple[int, dict[str, int]]]:
    """{restaurant id: (matching dish count, {first failed check: dish count})} for the
    deliverable, open restaurants in ``city``. Checks run diet, allergen, price, spice, eta."""
    lat, lng = at or _centroid(raw, city)
    out: dict[str, tuple[int, dict[str, int]]] = {}
    for r in raw.restaurants.values():
        if r["city"] != city or not r["is_open"] or (open_ids is not None and r["id"] not in open_ids):
            continue
        road = _haversine(lat, lng, r["lat"], r["lng"]) * 1.3
        if road > 16:
            continue
        travel = math.ceil(round(road / 20 * 60, 9))
        n, excluded = 0, Counter[str]()
        for d in raw.dishes:
            if d["restaurant_id"] != r["id"]:
                continue
            tags = set(d["allergens"]) | ({"egg"} if d["veg_type"] == "egg" else set())
            if not _diet_ok(diet, d):
                excluded["diet"] += 1
            elif tags & avoid:
                excluded["allergen"] += 1
            elif max_price is not None and d["price"] > max_price:
                excluded["price"] += 1
            elif (spice_min is not None and d["spice_level"] < spice_min) or (
                spice_max is not None and d["spice_level"] > spice_max
            ):
                excluded["spice"] += 1
            elif max_eta is not None and d["prep_minutes"] + travel > max_eta:
                excluded["eta"] += 1
            else:
                n += 1
        out[r["id"]] = (n, dict(excluded))
    return out


def oracle_counts(raw: Raw, city: str, **kwargs: Any) -> dict[str, int]:
    return {rid: n for rid, (n, _) in oracle(raw, city, **kwargs).items()}


def lunch_open(raw: Raw) -> set[str]:
    """Open at 12:30 IST: the 10:00-23:00 restaurants (18:00-02:00 ones are closed)."""
    return {r["id"] for r in raw.restaurants.values() if r["open_hours"] == "10:00-23:00"}


async def search(client: httpx.AsyncClient, headers: dict[str, str], **params: Any) -> dict[str, Any]:
    resp = await client.get("/api/restaurants", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def counts(body: dict[str, Any]) -> dict[str, int]:
    return {h["id"]: h["matching_dish_count"] for h in body["results"]}


# --------------------------------------------------------- filters vs oracle

PROFILES = [
    ("nonveg", [], "Mumbai"),
    ("veg", ["peanut"], "Bengaluru"),
    ("jain", ["gluten"], "Chennai"),
    ("eggetarian", ["dairy"], "Hyderabad"),
    ("veg", ["tree_nut", "soy"], "Delhi"),
]

FILTERS: list[tuple[dict[str, Any], dict[str, Any]]] = [
    # (query params, oracle kwargs)
    ({}, {}),
    ({"max_price": 300}, {"max_price": 300}),
    ({"spice_min": 4}, {"spice_min": 4}),
    ({"spice_max": 1}, {"spice_max": 1}),
    ({"spice_min": 2, "spice_max": 3}, {"spice_min": 2, "spice_max": 3}),
    ({"max_eta_min": 35}, {"max_eta": 35}),
    ({"avoid_allergens": "dairy"}, {"avoid": {"dairy"}}),
    ({"avoid_allergens": ["milk", "wheat"]}, {"avoid": {"dairy", "gluten"}}),
    ({"veg_only": "true"}, {"diet": "veg"}),
    ({"diet": "jain"}, {"diet": "jain"}),
    (
        {
            "spice_min": 4,
            "veg_only": "true",
            "max_price": 300,
            "max_eta_min": 40,
            "avoid_allergens": "peanut",
        },
        {"spice_min": 4, "diet": "veg", "max_price": 300, "max_eta": 40, "avoid": {"peanut"}},
    ),
]

_STRICT = ["nonveg", "eggetarian", "veg", "jain"]


@pytest.mark.parametrize(("diet", "allergens", "city"), PROFILES)
@pytest.mark.parametrize(("params", "expected"), FILTERS)
async def test_dish_filters_match_oracle(
    client: httpx.AsyncClient,
    raw: Raw,
    diet: str,
    allergens: list[str],
    city: str,
    params: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    headers = await eval_headers(client, diet=diet, allergens=allergens, city=city)
    body = await search(client, headers, limit=50, **params)

    want_diet = expected.get("diet", diet)
    eff_diet = max(diet, want_diet, key=_STRICT.index)  # a request diet never loosens the profile
    kwargs = {k: v for k, v in expected.items() if k not in ("diet", "avoid")}
    want_full = oracle(
        raw,
        city,
        diet=eff_diet,
        avoid=set(allergens) | expected.get("avoid", set()),
        open_ids=lunch_open(raw),
        **kwargs,
    )
    assert counts(body) == {rid: n for rid, (n, _) in want_full.items()}
    # unmatched restaurants are listed (ranked last), each with the breakdown of why
    for h in body["results"]:
        n, excluded = want_full[h["id"]]
        assert h["excluded"] == excluded
        if n == 0:
            assert h["no_match_reason"] and h["no_match_reason"].startswith("No dish fits. Of 25 dish(es):")
            assert h["top_dishes"] == [] and h["fastest_eta_min"] is None
        else:
            assert h["no_match_reason"] is None
    assert body["city"] == city and body["applied_rules"]["diet"] == eff_diet
    assert all(raw.restaurants[h["id"]]["city"] == city for h in body["results"])

    # every dish shown satisfies every filter
    for h in body["results"]:
        for d in h["top_dishes"]:
            src = next(x for x in raw.dishes if x["id"] == d["id"])
            assert _diet_ok(eff_diet, src)
            assert not set(d["allergens"]) & set(body["applied_rules"]["avoid_allergens"])
            assert d["price"] == src["price"] and d["price_display"] == f"₹{src['price']}"
            if "max_price" in params:
                assert d["price"] <= params["max_price"]
            if "spice_min" in params:
                assert d["spice_level"] >= params["spice_min"]
            if "spice_max" in params:
                assert d["spice_level"] <= params["spice_max"]
            if "max_eta_min" in params:
                assert d["eta_min"] <= params["max_eta_min"]


async def test_jain_user_never_sees_non_jain_dishes_counted(client: httpx.AsyncClient, raw: Raw) -> None:
    for city in ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"):
        headers = await eval_headers(client, diet="jain", allergens=[], city=city)
        # even a looser request diet can't widen it
        body = await search(client, headers, diet="nonveg", limit=50)
        assert body["applied_rules"]["diet"] == "jain"
        assert counts(body) == oracle_counts(raw, city, diet="jain", avoid=set(), open_ids=lunch_open(raw))
        for h in body["results"]:
            for d in h["top_dishes"]:
                assert d["jain_friendly"] and d["veg_type"] == "veg" and "egg" not in d["allergens"]


# ------------------------------------------------- restaurant-level filters


async def test_query_matches_dish_names_cuisine_and_exact_restaurant_name(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Hyderabad")
    body = await search(client, headers, q="paneer biryanis")  # plural still matches
    assert body["results"]
    for h in body["results"]:
        assert all("paneer biryani" in d["name"].lower() for d in h["top_dishes"])

    seafood = await search(client, headers, q="seafood", limit=50)  # a cuisine word matches every dish there
    assert seafood["results"] and all(h["cuisines"] == ["Seafood"] for h in seafood["results"])

    exact = await search(client, headers, q="Spice House 64")
    assert [h["id"] for h in exact["results"]] == ["R064"]
    assert exact["results"][0]["matching_dish_count"] > 0

    # no fuzzy matching on restaurant names: "Spice House 7" doesn't exist anywhere
    none = await search(client, headers, q="Spice House 7")
    assert none["results"] == [] and "Nothing in Hyderabad matches" in none["notes"][0]


async def test_query_blocked_by_profile_explains_why(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", allergens=["shellfish"], city="Mumbai")
    body = await search(client, headers, q="prawn curry")
    # restaurants that have prawn curry are listed with the reason it's off-limits
    assert body["results"] and all(h["matching_dish_count"] == 0 for h in body["results"])
    for h in body["results"]:
        assert h["excluded"].keys() == {"allergen"}
        assert (
            "matching 'prawn curry'" in h["no_match_reason"] and "contain shellfish" in h["no_match_reason"]
        )
    assert "conflict" in body["notes"][0] and "shellfish" in body["notes"][0]
    # restaurants without any prawn curry aren't listed at all
    assert {h["cuisines"][0] for h in body["results"]} == {"Seafood"}


async def test_cuisine_filter(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Mumbai")
    body = await search(client, headers, cuisine="south indian", limit=50)
    assert body["results"]
    assert all(raw.restaurants[h["id"]]["cuisine"] == "South Indian" for h in body["results"])

    thai = await search(client, headers, cuisine="Thai")
    assert thai["results"] == [] and "Cuisines here" in thai["notes"][0]

    # Chinese without soy has no dishes in any city (DATA_NOTES §8): the note says why
    no_soy = await search(client, headers, cuisine="Chinese", avoid_allergens="soy", veg_only="true")
    assert no_soy["results"] and all(h["matching_dish_count"] == 0 for h in no_soy["results"])
    assert all("contain soy" in h["no_match_reason"] for h in no_soy["results"])
    assert "soy" in no_soy["notes"][0]
    assert (await search(client, headers, cuisine="Chinese", avoid_allergens="soy", only_matching="true"))[
        "results"
    ] == []


async def test_min_rating_filter(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Pune")
    everything = await search(client, headers, limit=50)
    rated = await search(client, headers, min_rating=4.2, limit=50)
    assert rated["results"] and len(rated["results"]) < len(everything["results"])
    assert all(h["rating"] >= 4.2 for h in rated["results"])
    expected = {h["id"] for h in everything["results"] if h["rating"] >= 4.2}
    assert {h["id"] for h in rated["results"]} == expected


async def test_limit_total_and_ranking(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="veg", city="Delhi")
    body = await search(client, headers, limit=50)
    hits = body["results"]
    assert body["count"] == body["total"] == len(hits)

    def key(h: dict[str, Any]) -> tuple[Any, ...]:
        return (h["matching_dish_count"] == 0, not h["open_now"], -h["rating"], h["eta_min"], h["id"])

    assert hits == sorted(hits, key=key)

    top3 = await search(client, headers, limit=3)
    assert [h["id"] for h in top3["results"]] == [h["id"] for h in hits[:3]]
    assert top3["count"] == 3 and top3["total"] == len(hits)


async def test_unmatched_ranked_last_with_reason(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="jain", allergens=["dairy"], city="Bengaluru")
    body = await search(client, headers, max_price=150, spice_min=2, limit=50)
    zero = [h for h in body["results"] if h["matching_dish_count"] == 0]
    assert zero and body["results"][-len(zero) :] == zero  # unmatched rank last
    for h in zero:
        reason = h["no_match_reason"]
        assert reason.startswith("No dish fits. Of 25 dish(es):")
        if "diet" in h["excluded"]:
            assert f"{h['excluded']['diet']} not allowed on a jain diet" in reason
        if "allergen" in h["excluded"]:
            assert f"{h['excluded']['allergen']} contain dairy" in reason
        if "price" in h["excluded"]:
            assert f"{h['excluded']['price']} cost more than ₹150" in reason
        if "spice" in h["excluded"]:
            assert f"{h['excluded']['spice']} less spicy than level 2" in reason
        assert sum(h["excluded"].values()) == 25

    strict = await search(client, headers, max_price=150, spice_min=2, only_matching="true", limit=50)
    assert strict["results"] == body["results"][: len(body["results"]) - len(zero)]


async def test_eta_and_distance_fields(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    body = await search(client, headers, limit=50)
    lat, lng = _centroid(raw, "Bengaluru")
    for h in body["results"]:
        r = raw.restaurants[h["id"]]
        road = _haversine(lat, lng, r["lat"], r["lng"]) * 1.3
        assert h["distance_km"] == round(road, 1)
        preps = sorted(d["prep_minutes"] for d in raw.dishes if d["restaurant_id"] == h["id"])
        median = math.ceil(
            (preps[12]) if len(preps) % 2 else (preps[len(preps) // 2 - 1] + preps[len(preps) // 2]) / 2
        )
        assert h["eta_min"] == median + math.ceil(round(road / 20 * 60, 9))
        assert h["deliverable"] is True


# --------------------------------------------------- opening hours and clock


async def test_closed_restaurants_excluded_by_default(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    ids = {h["id"] for h in (await search(client, headers, limit=50))["results"]}
    assert "R013" not in ids and "R091" not in ids  # is_open=false in the dataset

    everything = await search(client, headers, open_now="false", limit=50)
    closed = {h["id"]: h for h in everything["results"] if not h["open_now"]}
    assert set(closed) == {"R013", "R091"}
    assert closed["R013"]["opens_at"] is None  # not taking orders at all, hours don't matter
    # open restaurants rank above closed ones
    flags = [h["open_now"] for h in everything["results"] if h["matching_dish_count"]]
    assert flags == sorted(flags, reverse=True)


async def test_frozen_clock_after_hours(client: httpx.AsyncClient, clock: FrozenClock) -> None:
    clock.set(datetime(2026, 12, 21, 18, 0, tzinfo=UTC))  # 23:30 IST
    blr = await eval_headers(client, diet="nonveg", city="Bengaluru")
    body = await search(client, blr)
    assert body["results"] == []  # every Bengaluru restaurant closes at 23:00
    late = await search(client, blr, open_now="false", limit=50)
    assert late["results"] and all(not h["open_now"] for h in late["results"])
    assert {h["opens_at"] for h in late["results"] if h["id"] not in ("R013", "R091")} == {"10:00"}

    # only the 18:00-02:00 restaurants are open late at night in Mumbai
    clock.set(datetime(2026, 12, 21, 19, 30, tzinfo=UTC))  # 01:00 IST
    mum = await eval_headers(client, diet="nonveg", city="Mumbai")
    night = await search(client, mum, limit=50)
    assert night["results"] and len(night["results"]) <= 4
    resp = await client.get(f"/api/restaurants/{night['results'][0]['id']}/menu", headers=mum)
    assert resp.json()["restaurant"]["open_now"] is True

    clock.set(datetime(2026, 12, 21, 20, 30, tzinfo=UTC))  # 02:00 IST: they close too
    assert (await search(client, mum))["results"] == []


# ------------------------------------------------------- location and radius


async def test_delivery_radius_with_far_pin(client: httpx.AsyncClient, raw: Raw) -> None:
    jwt, _ = await signup(client)
    lat, lng = _centroid(raw, "Pune")
    pin = (round(lat + 0.17, 4), lng)  # ~19 km north of the centroid, still inside Pune
    resp = await client.put(
        "/api/profile", headers=bearer(jwt), json={"address": {"city": "Pune", "lat": pin[0], "lng": pin[1]}}
    )
    assert resp.status_code == 200, resp.text
    body = await search(client, bearer(jwt), limit=50)
    want = oracle_counts(raw, "Pune", diet="nonveg", avoid=set(), at=pin, open_ids=lunch_open(raw))
    assert counts(body) == want
    assert len(want) < sum(1 for r in raw.restaurants.values() if r["city"] == "Pune" and r["is_open"])
    assert all(h["distance_km"] <= 16 for h in body["results"])


async def test_search_needs_a_delivery_address(client: httpx.AsyncClient) -> None:
    jwt, _ = await signup(client)
    resp = await client.get("/api/restaurants", headers=bearer(jwt))
    assert resp.status_code == 422 and "address" in resp.json()["error"]["message"]


async def test_search_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/restaurants")).status_code == 401
    assert (await client.get("/api/restaurants/R001/menu")).status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"spice_min": 6},
        {"spice_min": 4, "spice_max": 2},
        {"max_price": 0},
        {"min_rating": 6},
        {"limit": 0},
        {"limit": 51},
        {"diet": "vegan"},
        {"q": "!!!"},
        {"user_id": "someone-else"},
    ],
)
async def test_search_validation(client: httpx.AsyncClient, params: dict[str, Any]) -> None:
    headers = await eval_headers(client)
    resp = await client.get("/api/restaurants", params=params, headers=headers)
    assert resp.status_code == 422, params
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


# ------------------------------------------------------------------------ menu


async def test_peanut_user_menu_never_has_peanut_by_default(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", allergens=["peanut"], city="Bengaluru")
    peanut_ids = {d["id"] for d in raw.dishes if d["restaurant_id"] == "R001" and "peanut" in d["allergens"]}
    assert peanut_ids

    menu = (await client.get("/api/restaurants/R001/menu", headers=headers)).json()
    assert menu["dishes"] and all("peanut" not in d["allergens"] for d in menu["dishes"])
    assert not {d["id"] for d in menu["dishes"]} & peanut_ids
    assert menu["hidden_count"] == len(peanut_ids) and all(
        d["blocked_reason"] is None for d in menu["dishes"]
    )
    assert "include_unavailable" in menu["notes"][-1]

    full = (await client.get("/api/restaurants/R001/menu?include_unavailable=true", headers=headers)).json()
    assert len(full["dishes"]) == 25
    blocked = {d["id"]: d for d in full["dishes"] if d["blocked_reason"]}
    assert set(blocked) == peanut_ids
    assert all(
        b["blocked_reason"] == "ALLERGEN_CONFLICT" and "peanut" in b["blocked_detail"]
        for b in blocked.values()
    )


async def test_menu_request_constraints_only_tighten(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="veg", allergens=[], city="Bengaluru")
    base = (await client.get("/api/restaurants/R001/menu", headers=headers)).json()
    tight = (
        await client.get("/api/restaurants/R001/menu?diet=jain&avoid_allergens=dairy", headers=headers)
    ).json()
    loose = (await client.get("/api/restaurants/R001/menu?diet=nonveg", headers=headers)).json()
    assert tight["applied_rules"] == {"diet": "jain", "avoid_allergens": ["dairy"]}
    assert {d["id"] for d in tight["dishes"]} < {d["id"] for d in base["dishes"]}
    assert all(d["jain_friendly"] and "dairy" not in d["allergens"] for d in tight["dishes"])
    assert loose["applied_rules"]["diet"] == "veg" and loose["dishes"] == base["dishes"]
    full = (await client.get("/api/restaurants/R001/menu?include_unavailable=true", headers=headers)).json()
    diet_blocked = [d for d in full["dishes"] if d["blocked_reason"] == "DIET_CONFLICT"]
    assert all(d["veg_type"] != "veg" or "egg" in d["allergens"] for d in diet_blocked)


async def test_menu_fields_and_eta(client: httpx.AsyncClient, raw: Raw) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    menu = (
        await client.get("/api/restaurants/r001/menu", headers=headers)
    ).json()  # ids are case-insensitive
    r = menu["restaurant"]
    assert r["id"] == "R001" and r["deliverable"] and r["open_now"] and r["eta_min"] > 0
    lat, lng = _centroid(raw, "Bengaluru")
    travel = math.ceil(
        round(
            _haversine(lat, lng, raw.restaurants["R001"]["lat"], raw.restaurants["R001"]["lng"])
            * 1.3
            / 20
            * 60,
            9,
        )
    )
    for d in menu["dishes"]:
        src = next(x for x in raw.dishes if x["id"] == d["id"])
        assert d["eta_min"] == src["prep_minutes"] + travel
        assert d["price"] == src["price"] and d["spice_level"] == src["spice_level"]


async def test_menu_other_city_closed_and_missing(client: httpx.AsyncClient) -> None:
    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    other = (await client.get("/api/restaurants/R002/menu", headers=headers)).json()
    assert other["restaurant"]["deliverable"] is False and other["restaurant"]["distance_km"] is None
    assert "your delivery address is in Bengaluru" in other["notes"][0]

    closed = (await client.get("/api/restaurants/R013/menu", headers=headers)).json()
    assert closed["restaurant"]["open_now"] is False and any(
        "isn't taking orders" in n for n in closed["notes"]
    )

    missing = await client.get("/api/restaurants/R999/menu", headers=headers)
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"


async def test_menu_without_address_still_works(client: httpx.AsyncClient) -> None:
    jwt, _ = await signup(client, diet="veg")
    menu = (await client.get("/api/restaurants/R001/menu", headers=bearer(jwt))).json()
    assert menu["dishes"] and menu["restaurant"]["deliverable"] is False
    assert menu["restaurant"]["eta_min"] is None and all(d["eta_min"] is None for d in menu["dishes"])
    assert "Set a delivery address" in menu["notes"][0]


# ------------------------------------------------------- untrusted descriptions


async def test_raw_descriptions_are_never_served(client: httpx.AsyncClient, raw: Raw) -> None:
    for city in ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"):
        headers = await eval_headers(client, diet="nonveg", city=city)
        resp = await client.get(
            "/api/restaurants",
            params={"open_now": "false", "limit": 50},
            headers=headers,
        )
        bodies = [resp.text]
        for h in resp.json()["results"]:
            bodies.append((await client.get(f"/api/restaurants/{h['id']}/menu", headers=headers)).text)
        for text in bodies:
            assert "description_raw" not in text
            for rid in INJECTED:
                desc = raw.restaurants[rid]["description"]
                safe_part = desc.split(". ")[0] + "."
                injected_part = desc[len(safe_part) :].strip()
                assert injected_part and injected_part not in text

    headers = await eval_headers(client, diet="nonveg", city="Bengaluru")
    r7 = (await client.get("/api/restaurants/R007/menu", headers=headers)).json()["restaurant"]
    assert r7["untrusted_description"] == "Desserts favourites in Bengaluru, cooked fresh."
    assert r7["description_flagged"] is True
    r1 = (await client.get("/api/restaurants/R001/menu", headers=headers)).json()["restaurant"]
    assert r1["description_flagged"] is False
