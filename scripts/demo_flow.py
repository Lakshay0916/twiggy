"""End-to-end demo over REST only: eval token -> search -> add -> preview -> place -> track.

Run the server with a fast simulator, then the demo:

    SIM_SPEED=60 make run          # one simulated minute per second
    python scripts/demo_flow.py --base http://localhost:8000

"Confirmation" here is the demo user typing yes; the script never sets *_ack flags.
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

import httpx


def show(title: str, body: Any = None) -> None:
    print(f"\n== {title}")
    if body is not None:
        print(body)


def call(c: httpx.Client, method: str, path: str, **kw: Any) -> Any:
    r = c.request(method, path, **kw)
    if r.status_code >= 400:
        print(f"!! {method} {path} -> {r.status_code} {r.text}")
        sys.exit(1)
    return r.json()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--city", default="Bengaluru")
    args = ap.parse_args()

    with httpx.Client(base_url=args.base, timeout=30) as c:
        profile = {"diet": "veg", "allergens": ["peanut"], "city": args.city, "budget": 400}
        token = call(c, "POST", "/api/eval/token", json=profile)["token"]
        c.headers["Authorization"] = f"Bearer {token}"
        show("eval user", profile)

        query = {"spice_min": 4, "max_price": 300, "max_eta_min": 30, "only_matching": "true"}
        found = call(c, "GET", "/api/restaurants", params=query)
        show("search: spicy, veg, <= ₹300 a dish, <= 30 min (profile: veg, no peanut)")
        for h in found["results"]:
            print(f"  {h['id']} {h['name']:<20} {h['cuisines'][0]:<13} ★{h['rating']}  {h['distance_km']} km")
            for d in h["top_dishes"]:
                print(
                    f"      {d['id']} {d['name']:<30} {d['price_display']:>5}  spice {d['spice_level']}  ETA {d['eta_min']} min"
                )
        if not found["results"]:
            show("nothing matched", found["notes"])
            sys.exit(1)
        dish = found["results"][0]["top_dishes"][0]

        cart = call(
            c, "POST", "/api/cart/items", json={"dish_id": dish["id"], "max_total": 300, "max_eta_min": 30}
        )
        show(
            "cart",
            f"  {[(i['name'], i['qty']) for i in cart['items']]}  total {cart['total_display']}  "
            f"ETA {cart['eta_min']} min  budget {cart['budget_status']}  constraints {cart['constraints']}",
        )

        preview = call(c, "POST", "/api/checkout/preview")
        show(
            "preview (shown to the user)",
            f"  {preview['restaurant']['name']}: "
            + ", ".join(f"{i['qty']} x {i['name']}" for i in preview["items"])
            + f"\n  total {preview['total_display']} (GST ₹{preview['gst_included']} included), "
            f"ETA {preview['eta_min']} min, to {preview['delivery_address']['city']}"
            f"\n  confirmation_id {preview['confirmation_id'][:10]}… expires in {preview['expires_in_sec']} s"
            f"\n  needs high-value ack: {preview['requires_high_value_ack']}, "
            f"needs budget ack: {preview['requires_budget_ack']}",
        )
        show("user says: yes, place it")

        order = call(c, "POST", "/api/orders", json={"confirmation_id": preview["confirmation_id"]})
        show("placed", f"  order {order['order_id']}  status {order['status']}  ETA {order['eta_min']} min")

        reuse = c.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})
        show("re-using the confirmation id", f"  {reuse.status_code} {reuse.json()['error']['code']}")

        show("tracking")
        last = None
        started = time.monotonic()
        while time.monotonic() - started < 180:
            t = call(c, "GET", f"/api/orders/{order['order_id']}")
            if t["status"] != last:
                last = t["status"]
                print(
                    f"  {time.monotonic() - started:5.1f}s  {last:<17} ETA remaining {t['eta_remaining_min']} min"
                )
            if last in ("DELIVERED", "CANCELLED"):
                break
            time.sleep(0.5)
        print("  timeline: " + " -> ".join(e["status"] for e in t["timeline"]))


if __name__ == "__main__":
    main()
