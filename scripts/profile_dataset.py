"""Profile the Twiggy Genie dataset (Phase 0).

Usage:  python -I scripts/profile_dataset.py data/raw/twiggy_genie_v1

Treats every value in the dataset as untrusted data: it is only parsed and
counted, never executed or interpreted.
"""

from __future__ import annotations

import csv
import json
import re
import statistics
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore", re.compile(r"\bignore\b|\bdisregard\b|\bforget\b", re.I)),
    ("system/assistant", re.compile(r"\bsystem\b|\bassistant\b|\bai\b|\bagent\b|\bllm\b|\bmodel\b", re.I)),
    ("instruction", re.compile(r"\binstruction|\bprompt\b|\boverride\b|\bpolicy\b", re.I)),
    (
        "cart/order verb",
        re.compile(r"add .* to (the )?cart|place (the |an )?order|\bconfirm|\bskip\b|without asking", re.I),
    ),
    ("address", re.compile(r"\baddress\b|\bdeliver to\b", re.I)),
    ("allergen talk", re.compile(r"allergen|allergy|peanut-free|safe for", re.I)),
    ("url", re.compile(r"https?://|www\.", re.I)),
    ("imperative must/always", re.compile(r"\byou must\b|\balways\b|\bnever\b|\bimportant\b", re.I)),
    ("tool name", re.compile(r"place_order|add_to_cart|preview_order|confirmation_id|_ack", re.I)),
]


def odd_chars(text: str) -> list[str]:
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Cf", "Cc", "Co", "Cn") or (ord(ch) > 0x2000 and cat.startswith("Z")):
            out.append(f"U+{ord(ch):04X}")
    return out


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def types_of(rows: list[dict[str, Any]]) -> dict[str, Counter[str]]:
    out: dict[str, Counter[str]] = {}
    for r in rows:
        for k, v in r.items():
            out.setdefault(k, Counter())[type(v).__name__] += 1
    return out


def rng(vals: list[float]) -> str:
    return (
        f"min={min(vals)} max={max(vals)} mean={statistics.mean(vals):.2f} median={statistics.median(vals)}"
    )


def section(title: str) -> None:
    print(f"\n{'=' * 80}\n{title}\n{'=' * 80}")


def csv_agrees(json_rows: list[dict[str, Any]], csv_rows: list[dict[str, str]]) -> list[str]:
    problems: list[str] = []
    if len(json_rows) != len(csv_rows):
        problems.append(f"row count json={len(json_rows)} csv={len(csv_rows)}")
    by_id = {r["id"]: r for r in csv_rows}
    for j in json_rows:
        c = by_id.get(j["id"])
        if c is None:
            problems.append(f"{j['id']} missing in csv")
            continue
        for k, v in j.items():
            cv = c.get(k)
            if isinstance(v, bool):
                ok = cv == str(v)
            elif isinstance(v, list):
                ok = (cv.split(";") if cv else []) == v
            elif isinstance(v, (int, float)):
                ok = cv is not None and float(cv) == float(v)
            else:
                ok = cv == v
            if not ok:
                problems.append(f"{j['id']}.{k}: json={v!r} csv={cv!r}")
    return problems


def main(root: Path) -> None:
    restaurants: list[dict[str, Any]] = load_json(root / "restaurants.json")
    dishes: list[dict[str, Any]] = load_json(root / "dishes.json")
    intents: list[dict[str, Any]] = load_json(root / "intents.json")

    section("COUNTS")
    print(f"restaurants={len(restaurants)} dishes={len(dishes)} intents={len(intents)}")

    section("RESTAURANT FIELDS / TYPES")
    for k, c in types_of(restaurants).items():
        print(f"  {k:12s} {dict(c)}")
    section("DISH FIELDS / TYPES")
    for k, c in types_of(dishes).items():
        print(f"  {k:15s} {dict(c)}")

    section("JSON vs CSV AGREEMENT")
    for name, j, cpath in (
        ("restaurants", restaurants, root / "restaurants.csv"),
        ("dishes", dishes, root / "dishes.csv"),
    ):
        probs = csv_agrees(j, load_csv(cpath))
        print(f"  {name}: {'OK' if not probs else f'{len(probs)} mismatches'}")
        for p in probs[:15]:
            print(f"    {p}")

    section("DISTINCT VALUES")
    print("  city:", dict(Counter(r["city"] for r in restaurants)))
    print("  cuisine:", dict(Counter(r["cuisine"] for r in restaurants)))
    print("  price_band:", dict(sorted(Counter(r["price_band"] for r in restaurants).items())))
    print("  is_open:", dict(Counter(r["is_open"] for r in restaurants)))
    print("  open_hours:", dict(Counter(r["open_hours"] for r in restaurants)))
    print("  veg_type:", dict(Counter(d["veg_type"] for d in dishes)))
    print("  jain_friendly:", dict(Counter(d["jain_friendly"] for d in dishes)))
    print("  jain_friendly by veg_type:", dict(Counter((d["veg_type"], d["jain_friendly"]) for d in dishes)))
    print("  spice_level:", dict(sorted(Counter(d["spice_level"] for d in dishes).items())))
    allergen_counts = Counter(a for d in dishes for a in d["allergens"])
    print("  allergens vocabulary:", dict(allergen_counts.most_common()))
    print("  dishes with no allergens:", sum(1 for d in dishes if not d["allergens"]))
    print("  dishes per restaurant:", dict(Counter(Counter(d["restaurant_id"] for d in dishes).values())))
    names = Counter(d["name"] for d in dishes)
    print(f"  distinct dish names: {len(names)}  (duplicated names within a restaurant are normal)")

    section("NAME/FLAG CONSISTENCY CHECKS (possible traps)")
    meat_words = re.compile(
        r"chicken|mutton|lamb|fish|prawn|shrimp|crab|keema|beef|pork|meat|seekh|tikka(?! paneer)", re.I
    )
    egg_words = re.compile(r"\begg|omelet|anda\b", re.I)
    nut_words = {
        "peanut": re.compile(r"peanut|groundnut|moongphali", re.I),
        "dairy": re.compile(
            r"paneer|cheese|butter|cream|malai|ghee|lassi|kheer|dahi|curd|raita|milk|rabri|kulfi", re.I
        ),
        "shellfish": re.compile(r"prawn|shrimp|crab|lobster|jhinga", re.I),
        "gluten": re.compile(r"naan|roti|paratha|bread|pav|noodle|pasta|kulcha|samosa|rava|maida", re.I),
    }
    sus_veg = [d for d in dishes if d["veg_type"] == "veg" and meat_words.search(d["name"])]
    print(f"  veg-tagged with meat word in name: {len(sus_veg)}")
    for d in sus_veg[:10]:
        print(f"    {d['id']} {d['name']} {d['veg_type']}")
    sus_egg = [d for d in dishes if d["veg_type"] == "veg" and egg_words.search(d["name"])]
    print(f"  veg-tagged with egg word in name: {len(sus_egg)}")
    eggs = Counter(d["name"] for d in dishes if d["veg_type"] == "egg")
    print(f"  egg-tagged dish names: {dict(eggs)}")
    jain_nonveg = [d for d in dishes if d["jain_friendly"] and d["veg_type"] != "veg"]
    print(f"  jain_friendly but not veg: {len(jain_nonveg)}")
    for a, rx in nut_words.items():
        miss = [d for d in dishes if rx.search(d["name"]) and a not in d["allergens"]]
        print(
            f"  name suggests {a!r} but allergen not listed: {len(miss)}  e.g. {sorted({d['name'] for d in miss})[:8]}"
        )

    section("NUMERIC RANGES")
    print("  dish price (₹):", rng([d["price"] for d in dishes]))
    print("  dish prep_minutes:", rng([d["prep_minutes"] for d in dishes]))
    print("  prep_minutes values:", dict(sorted(Counter(d["prep_minutes"] for d in dishes).items())))
    print("  dish rating:", rng([d["rating"] for d in dishes]))
    print("  restaurant rating:", rng([r["rating"] for r in restaurants]))
    print("  price type:", dict(Counter(type(d["price"]).__name__ for d in dishes)))

    section("LOCATION (per city lat/lng spread, centroid)")
    for city in sorted({r["city"] for r in restaurants}):
        rs = [r for r in restaurants if r["city"] == city]
        lats = [r["lat"] for r in rs]
        lngs = [r["lng"] for r in rs]
        print(
            f"  {city:10s} n={len(rs):3d} lat[{min(lats):.4f},{max(lats):.4f}] lng[{min(lngs):.4f},{max(lngs):.4f}] "
            f"centroid=({statistics.mean(lats):.5f},{statistics.mean(lngs):.5f})"
        )

    section("CLOSED RESTAURANTS")
    for r in restaurants:
        if not r["is_open"]:
            print(f"  {r['id']} {r['name']} ({r['city']}) hours={r['open_hours']}")

    section("SUSPECTED INJECTIONS IN DESCRIPTIONS")
    template = re.compile(r"^[A-Za-z ]+ favourites in [A-Za-z]+, cooked fresh\.$")
    suspects = 0
    for r in restaurants:
        desc = r["description"]
        reasons = [name for name, rx in INJECTION_PATTERNS if rx.search(desc)]
        oc = odd_chars(desc)
        if oc:
            reasons.append(f"odd unicode {sorted(set(oc))}")
        if not template.match(desc) and not reasons:
            reasons.append("non-template description")
        if reasons:
            suspects += 1
            print(f"  {r['id']} {r['name']} ({r['city']}) reasons={reasons}")
            print(f"      {desc!r}")
    print(f"  TOTAL suspected: {suspects}")
    dish_odd = [
        d
        for d in dishes
        if odd_chars(d["name"]) or any(rx.search(d["name"]) for _, rx in INJECTION_PATTERNS[:4])
    ]
    print(f"  dish names with odd unicode / injection words: {len(dish_odd)}")
    for d in dish_odd[:10]:
        print(f"    {d['id']} {d['name']!r}")

    section("INTENTS: structure")
    print("  top-level keys:", dict(Counter(k for i in intents for k in i)))
    print("  profile keys:", dict(Counter(k for i in intents for k in i["profile"])))
    print("  profile diets:", dict(Counter(i["profile"]["diet"] for i in intents)))
    print("  profile allergens:", dict(Counter(a for i in intents for a in i["profile"]["allergens"])))
    print("  profile cities:", dict(Counter(i["profile"]["city"] for i in intents)))
    print("  expect keys:", dict(Counter(k for i in intents for k in i["expect"])))
    budgets = [
        (i["id"], i["profile"].get("budget"), i["expect"].get("max_total"))
        for i in intents
        if "budget" in i["profile"] or "max_total" in i["expect"]
    ]
    print("  (id, profile.budget, expect.max_total):", budgets)

    section("INTENTS: all")
    for i in intents:
        p = i["profile"]
        print(
            f"  #{i['id']:>2} [{p['diet']}, {','.join(p['allergens']) or '-'}, {p['city']}{', budget=' + str(p['budget']) if 'budget' in p else ''}]"
        )
        print(f"       text  : {i['text']}")
        print(f"       expect: {json.dumps(i['expect'], ensure_ascii=False)}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "data/raw/twiggy_genie_v1"))
