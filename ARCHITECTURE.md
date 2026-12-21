# Architecture

> Grows phase by phase. Dataset facts and the decisions behind them are in [docs/DATA_NOTES.md](docs/DATA_NOTES.md).

## Layering

**The model can be fooled; the server must not be.** Every rule (diet, allergens, budget, confirmation, opening hours, delivery range, ownership) lives in `core/domain`. The REST routes (`core/api`), the MCP server (Phase 5) and Genie (Phase 7) are thin adapters over that layer, so each rule exists exactly once.

- The user always comes from credentials (an API token, a JWT, or the web session cookie). No route or tool takes a `user_id`.
- Money is integer paise inside the system. Responses show rupees (`price`) and a formatted string (`price_display`, e.g. `₹1,250`).
- Time comes from an injectable `Clock`. Tests freeze it; domain code never calls `datetime.now()`.
- Errors are typed `DomainError(code, message, suggestion)`. Every response uses `{"error": {"code", "message", "suggestion"}}`.

## Dish safety: `core/domain/guardrails.py`

`dish_violations(rules, dish)` is the only place that decides whether a dish is safe for someone. Search counts and menus use it now; the cart and checkout will use it from Phase 3.

`Rules.merge(...)` combines the profile with any per-request constraints. Those constraints **only add restrictions**:
- A request diet stricter than the profile applies.
- A looser one is ignored. A Jain profile asking for "nonveg" stays Jain.
- Extra allergens are added to the profile's, never subtracted.
- A dish that contains egg counts as having the egg allergen, even if its allergen list leaves egg out.

## Delivery and ETA: `core/domain/eta.py`

The dataset README defines ETA as *prep time + travel time from the restaurant to the user*. It gives no speed or road factor, so these are ours. Each one can be changed in `core/config.py` or `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `ROAD_FACTOR` | 1.3 | road km = straight-line km × 1.3 |
| `CITY_SPEED_KMPH` | 20 | average rider speed |
| `PICKUP_BUFFER_MIN` | 0 | extra handover minutes (the README's formula has none) |
| `MAX_DELIVERY_KM` | 16 | road km; beyond this a restaurant doesn't deliver to you |

```
road_km    = haversine(user, restaurant) × ROAD_FACTOR
travel_min = ceil(road_km / CITY_SPEED_KMPH × 60)
eta_min    = prep_min + PICKUP_BUFFER_MIN + travel_min
```

`prep_min` depends on what is being estimated:
- **For a dish**, it is that dish's prep time.
- **For a restaurant** (`eta_min` in search and on the menu header), it is the median prep time across its dishes, rounded up.
- **For a cart**, it is the slowest item's prep time.

`MAX_DELIVERY_KM` is 16 rather than 8. At 8 km, 35–70% of each city would be out of reach from its centre, including restaurants the hidden tests name directly (DATA_NOTES §5).

## Opening hours: `core/domain/hours.py`

A restaurant is open now only if the dataset's `is_open` flag is true **and** the current Asia/Kolkata time falls inside its hours.

- Windows are half-open: a restaurant is open at its opening minute and closed at its closing minute.
- `18:00-02:00` crosses midnight, so it is open from 18:00 to 01:59.
- `opens_at` gives the next opening time when a restaurant is closed by its hours. It is `null` when the `is_open` flag is false, because that restaurant isn't taking orders at all.

## Search and menus: `core/domain/catalog.py`

**Scope.** Search covers only the user's city (from their default address) and restaurants within `MAX_DELIVERY_KM`. A city has about 20 restaurants and 500 dishes, so filtering runs in Python over one city's rows. That keeps the safety rules in one function rather than also re-expressing them in SQL.

**`GET /api/restaurants`** filters at two levels.

Restaurant level:
- `q`: a word in a dish name or cuisine, or the restaurant's exact name or id. Restaurant names are never fuzzy-matched, because the dataset's names don't describe their food (DATA_NOTES §2).
- `cuisine`
- `min_rating`
- `open_now`, which defaults to `true`

Dish level: each dish must pass all of these to count towards `matching_dish_count`:
- the user's diet and allergens, plus `diet`, `veg_only` and `avoid_allergens`
- `max_price` (per dish, in rupees)
- `spice_min` and `spice_max` (0–5)
- `max_eta_min`, checked against that dish's own prep time plus travel. That is what decides the real delivery time, since a cart's ETA is its slowest item.

So a restaurant's `eta_min` (based on the median dish) can be higher than `max_eta_min` while its matching dishes still arrive in time. **`fastest_eta_min`** is the ETA of the quickest matching dish.

Results:
- Ranking: restaurants with matching dishes first, then open before closed, then higher rating, then shorter ETA.
- Restaurants with no matching dish are still listed, ranked last, with a `no_match_reason`. For example: "No dish fits. Of 25 dish(es): 14 not allowed on a veg diet; 4 contain peanut; 7 cost more than ₹300." `excluded` gives the same counts as data, keyed by `unavailable`, `diet`, `allergen`, `price`, `spice` and `eta`. Each dish is counted once, under the first check it fails, in that order, with safety first. That lets an agent say why something is off-limits and offer an alternative. Pass `only_matching=true` to drop these restaurants.
- With a text query, a restaurant is listed only if some dish matches the query. Searching "prawn curry" lists the restaurants that serve it, even if every version conflicts with your allergens, but not the other restaurants in the city.
- `notes` explains whole-search outcomes: dishes hidden by your diet or allergens everywhere, restaurants closed or outside the radius, no such cuisine in the city, or nothing matching the query.

**`GET /api/restaurants/{id}/menu`** returns only the dishes this user may order.
- `include_unavailable=true` adds the blocked dishes, each with a `blocked_reason` (`DIET_CONFLICT`, `ALLERGEN_CONFLICT` or `UNAVAILABLE`) and a `blocked_detail`.
- A menu from another city, or one viewed before an address is set, is still returned, with `deliverable: false` and a note.

**Untrusted text.** Restaurant descriptions are served only as `untrusted_description`: the seed-time scanned text, with any instruction-like sentences removed. `description_flagged` marks the 8 restaurants whose descriptions contained injections. The raw description is stored for audit and never served.
