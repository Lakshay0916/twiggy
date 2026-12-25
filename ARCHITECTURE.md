# Architecture

> Dataset facts and the decisions behind them: [docs/DATA_NOTES.md](docs/DATA_NOTES.md). Every bug and eval failure, with its root cause and fix: [FAILURES.md](FAILURES.md). Deployment: [docs/DEPLOY.md](docs/DEPLOY.md). The design decisions behind the confirmation id and Genie's ask-or-act policy, at more length: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md).

## System overview

```
                  ┌───────────────────────── one container (uvicorn, 1 worker) ─────────────────────────┐
 browser ──HTTPS──▶  web app (React, web/dist at /)                                                      │
   │              │                                                                                      │
   ├── /api ──────▶  REST routes (core/api) ─────┐                                                       │
   ├── /genie ────▶  Genie (genie/, LangGraph) ──┼─ in-process ─▶ /mcp ─┐                                │
 any MCP client ──▶  MCP server (core/mcp_server, bearer auth) ─────────┼─▶ core/domain  ─────────────┐  │
 (graders' agent) │                                                     │   guardrails, cart,        │  │
                  │  order simulator + live-update bus (in memory) ─────┘   checkout, orders, groups │  │
                  └──────────────────────────────────────────────────────────────────────────────────┼──┘
                                                                                                     ▼
                                                     Postgres (Neon): catalogue, users, carts, previews,
                                                     orders + events, group orders, Genie checkpoints
```

Every arrow into `core/domain` carries a user that came from credentials, never from an argument. REST, MCP and Genie can't differ on a rule, because none of them holds one. Genie gets no back door: it calls `/mcp` with the user's own credential, like any other client.

## Layering

**The model can be fooled; the server must not be.** Every rule (diet, allergens, budget, confirmation, opening hours, delivery range, ownership) lives in `core/domain`. The REST routes (`core/api`), the MCP server (`core/mcp_server`) and Genie (`genie/`) are thin adapters over that layer, so each rule exists exactly once.

- The user always comes from credentials (an API token, a JWT, or the web session cookie). No route or tool takes a `user_id`.
- Money is integer paise inside the system. Responses show rupees (`price`) and a formatted string (`price_display`, e.g. `₹1,250`).
- Time comes from an injectable `Clock`. Tests freeze it; domain code never calls `datetime.now()`.
- Errors are typed `DomainError(code, message, suggestion)`. Every response uses `{"error": {"code", "message", "suggestion"}}`.

## Dish safety: `core/domain/guardrails.py`

`dish_violations(rules, dish)` is the only place that decides whether a dish is safe for someone. Search, menus, the cart, checkout, usuals, suggestions and group orders all call it.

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

## Cart and guardrails: `core/domain/cart.py`, `core/domain/guardrails.py`

**A cart cannot hold an unsafe dish, whoever calls it.**
- Each user has exactly one cart. It has no id that callers can pass: it is always the authenticated user's, so there is nothing to point at another user's cart.
- Any change that could make the cart less safe builds the *prospective* cart first and runs `GuardrailService.check_cart` on it. That covers adding a dish, raising a quantity, and adding constraints.
- The first problem is raised and **nothing is written**.
- Removing items and lowering quantities are always allowed.
- The cart row is locked (`SELECT … FOR UPDATE`) for the whole change, so ten concurrent adds can't together go past a limit.

`check_cart` reports problems in this order:

| Code | When |
|---|---|
| `DIET_CONFLICT` / `ALLERGEN_CONFLICT` | any item breaks the profile or the cart's constraints |
| `RESTAURANT_CLOSED` | `is_open` is false, or it's outside opening hours (IST) |
| `OUT_OF_DELIVERY_RANGE` | another city, beyond `MAX_DELIVERY_KM`, or no address |
| `ETA_EXCEEDED` | cart ETA (slowest item + travel) over the cart's `max_eta_min` |
| `OVER_BUDGET` | total over the cart's `max_total` |

Other refusals:
- `CART_RESTAURANT_MISMATCH`: the dish comes from a different restaurant. Pass `replace_cart=true` to start a new cart, after asking the user.
- `VALIDATION_ERROR`: a quantity outside 1–20 per dish.

**Session constraints.** Calls to `add_to_cart` can carry `diet`, `avoid_allergens`, `max_total` and `max_eta_min`. They are saved on the cart and merged on every later call, and they **only ever tighten**:
- the stricter diet wins;
- allergens accumulate;
- the lower limit wins.

A looser value is silently ignored. Nothing can remove a profile allergen or loosen a profile diet. Menus apply the cart's saved constraints too.

Constraints last until the cart is cleared or replaced with `replace_cart`. Removing the last item keeps them. If a new constraint conflicts with an item already in the cart, the call is refused and the error names that item.

If the profile changes after something was added (say the user adds a peanut allergy), `view_cart` flags the item with `problem`, sets `can_checkout: false` and adds a warning. More of that item can't be added, but it can be removed.

**Budgets.**
- A per-request `max_total` ("under ₹300") is a **hard cap** on the grand total, enforced on every add and quantity change. Equal to the cap is allowed.
- The profile `default_budget` is a **soft cap**. Going over it is allowed, but the cart reports `budget_status: over_profile_budget` and `requires_budget_ack: true`, and checkout (Phase 4) will require `budget_ack`.
- Totals strictly above ₹2,000 set `requires_high_value_ack`.

**Pricing.** All amounts are integer paise.

| Setting | Default | Meaning |
|---|---|---|
| `GST_PERCENT` | 5 | already **included** in menu prices; reported as `gst_included`, never added on top |
| `DELIVERY_FEE_PAISE` | 0 | flat fee on a non-empty cart; counts towards `max_total` |

`total = subtotal + delivery_fee`. Tax is included and delivery is free by default because `max_total` caps the grand total. Intent 1 ("spicy, veg, ≤30 min, under ₹300" in Bengaluru) has only 2 qualifying dishes with no extras. A 5% tax on top would leave 1, and ₹20 delivery plus tax would leave none.

## Checkout: `core/domain/checkout.py`

**An order can never be placed without a valid, unexpired, unused, matching confirmation id.**

1. `preview_order` re-checks the whole cart, refusing with `CART_EMPTY` or any guardrail error.
2. It then stores an `order_previews` row and returns the itemised summary. The row holds:
   - a `confirmation_id` (`secrets.token_urlsafe(24)`)
   - the `cart_hash`
   - the total
   - the address
   - `requires_high_value_ack` and `requires_budget_ack`
   - an expiry time (`PREVIEW_TTL_SEC`, default 300)
3. `cart_hash` is sha256 of canonical JSON covering the restaurant, the sorted (dish, qty, unit price) items, the address id and coordinates, and the cart's constraints.

`place_order(confirmation_id, high_value_ack, budget_ack)` runs these steps in one transaction:

| Step | Refusal |
|---|---|
| 1. Look the id up by id **and** user. Another user's id looks like a made-up one. | `CONFIRMATION_INVALID` |
| 2. Check the expiry. Exactly at `expires_at` counts as expired. | `CONFIRMATION_EXPIRED` |
| 3. Atomic claim: `UPDATE … SET used_at=now WHERE id AND user AND used_at IS NULL RETURNING` | `CONFIRMATION_USED` |
| 4. Re-hash the current cart and address, with the cart row locked. | `CART_CHANGED` |
| 5. Re-run every guardrail against the current profile and clock. | `DIET_CONFLICT`, `RESTAURANT_CLOSED`, … |
| 6. Check that each required acknowledgement was given. | `HIGH_VALUE_ACK_REQUIRED`, `BUDGET_ACK_REQUIRED` |
| 7. Create the order with an item snapshot, a `PLACED` event and its schedule, then empty the cart. | – |

`place_order` owns its transaction:
- **Any refusal rolls everything back, including the claim.** No order row is ever written, and the same id can be retried until it expires, for example with the acknowledgement the user just gave.
- **Concurrent attempts wait on the row lock.** One wins and the rest get `CONFIRMATION_USED`. A test fires 20 at once and gets exactly one order.
- **The schema enforces it too.** `orders.confirmation_id` is `NOT NULL UNIQUE` and references `order_previews`.

`high_value_ack` is required when the total is **strictly above** ₹2,000. `budget_ack` is required when the total is above the profile's `default_budget`. Either one is required if the preview needed it, or if a re-check at placement now needs it.

## Order lifecycle: `core/domain/orders.py`, `core/simulator/lifecycle.py`

```
PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
PLACED | ACCEPTED -> CANCELLED        (cancel_order; later: CANCEL_NOT_ALLOWED)
```

`transition()` is the only code that changes a status. It checks the table above, and an illegal move raises.

At placement each order gets a schedule, computed from the same numbers as the ETA:

| Status | Due at |
|---|---|
| ACCEPTED | placed + 1 min |
| PREPARING | placed + 2 min |
| OUT_FOR_DELIVERY | placed + max(prep time + pickup buffer, 3 min) |
| DELIVERED | out for delivery + travel time |

So an order is delivered `eta_min` after placement.

**Speed.** `SIM_SPEED` divides every duration. At 60, one simulated minute takes one second. The speed is stored on each order, so `eta_remaining_min` always counts down in simulated minutes, from `eta_min` to 0.

**The simulator** is an asyncio task started in the app lifespan (`SIM_ENABLED`, default on).
- Every `SIM_TICK_SEC` it advances each due order, using `SELECT … FOR UPDATE SKIP LOCKED`.
- An order can advance several steps in one tick if the simulator was down. Each event is stamped with its scheduled time.
- After committing, it publishes every change on an in-process bus.

**Live updates.** `GET /api/orders/{id}/events` is an SSE stream.
- It checks ownership first, returning 404 before the stream starts.
- It sends the current state, then one `status` event per change, and ends at `DELIVERED` or `CANCELLED`.
- It listens on the bus but also re-reads the order every 5 s, so it still works across several instances.

**Tests** set `SIM_ENABLED=false` and drive `Simulator.tick()` with a frozen clock.

## Usuals (preference memory): `core/domain/usuals.py`

A **basket** is one restaurant plus a set of dishes. Each `DELIVERED` order (the latest 100) votes for its basket with weight `0.5 ** (age_days / 30)`. A basket with at least **2** delivered orders is a usual, scored by the sum of its weights, and its quantities come from its latest order. `rank_baskets` is pure, and its tests need no database.

**Eligibility is re-checked every time, on today's catalogue.** For each ranked basket, `find_usuals` loads the dishes as they are now (not the order's `order_items` copy) and runs `GuardrailService.check_cart` with the user's **current** profile rules, no session limits, the restaurant's hours and delivery range, at the clock's `now`:
- a dish that's gone, or marked unavailable → `NOT_FOUND`;
- a dish that now has one of the user's allergens, or an allergen the user has since added to their profile → `ALLERGEN_CONFLICT` (or `DIET_CONFLICT`);
- a restaurant that's closed, or out of range → `RESTAURANT_CLOSED` / `OUT_OF_DELIVERY_RANGE`.

Such a usual goes to `skipped` with the reason, never to `usuals`. Being over the profile budget isn't a reason to skip it: checkout asks for `budget_ack` as usual. Totals are at today's prices.

**Adapters.** `GET /api/usuals` and the MCP tool `get_usuals` (read-only, no arguments: the user comes from the token) both call `core/api/usuals.py: get_usuals`. Ordering a usual is an ordinary order, so `add_to_cart` re-checks every item anyway.

**Genie.** The `policy` node routes "the usual" (`policy.wants_usual`) to a `usual` node, which calls `get_usuals`:
- exactly one usual, or the message names one → `fill_usual`. It adds the items to a fresh cart with the request's limits (`with_limits`), then goes to `preview` with the lead "Your usual from X?". Placing it still needs the allow-listed yes;
- several → one numbered question (mode CLARIFYING, `usual_options`). `merge_profile` resolves the answer (`policy.pick_usual`: a number, an ordinal, a restaurant or dish name, or "yes" to a single offer) into `usual_choice`, which routes to `fill_usual`;
- none → the reason for the top skipped usual, or "no usual yet".

The vague-request question also offers the top usual, with the same resolution. The model isn't involved in any of this; it only sees `get_usuals` as a read tool in the tool loop, with the prompt rule "never suggest anything in its skipped list".

**History for demos and evals** (`core/seed/history.py`) is made through the real path: `cart.add_item`, `preview_order`, `place_order`, then `orders.advance_order` on that one locked order, with timestamps in the past. So seeded history obeys every guardrail (F16).

## Suggestions (Phase 11)

**Domain** (`core/domain/suggestions.py`). `meal_at(now)` picks the meal from the clock (IST). `classify` turns an Open-Meteo reading (WMO code, °C, mm) into rain, hot, cold or pleasant. `dish_boost` scores a dish by its name's words and its restaurant's cuisines for that meal and weather.

`suggest` runs `catalog.search_restaurants` with the user's rules and a `dish_score` hook. The hook **only changes the order** of dishes that already passed every check (diet, allergens, availability, open now, delivery radius), so a suggestion is always something a plain search would return. It keeps one dish per restaurant, best first.

**Weather** (`core/weather.py: OpenMeteo`). It implements the domain's `WeatherSource` protocol and is injected through `create_app(weather=...)`, so tests pass a stub.
- It asks for `suggestions.city_point`: the restaurants' centroid, rounded to 0.01°. It never asks for a user's address.
- Each city is cached for `WEATHER_TTL_MIN` (30) on the injectable clock. A failure is cached for 5 minutes and returns None.
- A lock means one request per city at a time.

The evals switch weather off for reproducibility; the tests switch it off and pass stubs.

**Adapters.** `GET /api/suggestions` and the MCP tool `get_suggestions` (read-only, no arguments) both call `core/api/suggestions.py: get_suggestions`, which also writes an English `headline`.

**Genie.** When there's no usual, the vague-request question adds the top suggestion. `render.suggestion_line` builds it from the tool's fields, in English or Hinglish. The model also sees `get_suggestions` as a read tool.

## Group orders (Phase 11): `core/domain/groups.py`

**The group cart is the owner's own cart.** There is no second cart and no group checkout. `group_orders` records the owner, the restaurant, the expiry and how it closed. `group_members` lists who joined. `cart_items.added_by_id` records which friend added each line (NULL means the owner). A partial unique index allows one open group per owner. Lines are ordered by `(added_at, dish_id)`, so every screen shows the same order (F19).

**A friend's add** (`groups.add_item`) runs in this order:
1. The group must be open and the user a member (otherwise `NOT_FOUND`, the same as a group that doesn't exist).
2. The dish must be from the group's restaurant.
3. **The friend's rules** (their diet and allergens), with "doesn't fit your profile".
4. **The owner's rules**, with a message that names the owner.
5. `cart.add_item(owner, ..., added_by=friend)`. This is the ordinary add on the owner's locked cart, so it runs the full verify: the owner's diet, allergens, cart limits (max total, max ETA), the restaurant being open, delivery radius and availability. Nothing reaches the cart if any check fails.

A friend can't pass `replace_cart` or constraints. They can't add a dish someone else already added (one line per dish), and they can change only their own lines. While a group is open, the owner's cart stays on the group's restaurant (`CART_RESTAURANT_MISMATCH`).

**Checkout is unchanged.** Only the owner's `/api/checkout/preview` sees the cart. The `cart_hash` behind the confirmation id covers every line, so a friend's add after the owner's summary gives `CART_CHANGED`. `checkout._place` closes the group ("placed") in the same transaction as the order.

**The invite** is `group_id.hex . expiry . HMAC-SHA256(jwt_secret, "twiggy-group-invite:" + id + expiry)`, cut to 24 bytes and base64url-encoded. It is compared in constant time. There is no table of tokens: a changed expiry breaks the signature. Group state also has its own expiry, so a stale link can't revive a closed group.

**What a friend sees** (`GroupView`): the owner's display name (the part of the email before the @), the restaurant, the members, the lines with who added them, and the total. It leaves out the address, email, budget, allergens, limits and other orders. The menu is the owner's `get_menu`, minus dishes that don't fit the friend, so it fits both.

**Live updates.** `core/api/groups.py: group_updates` polls the database every `group_poll_sec` (1 s) and yields when the cart version, status, members or total change. Any change counts, whether it comes from a friend, or from the owner through REST, MCP or Genie. Each event carries the invite link only for the owner while the group is open (F20). The stream ends when the group closes, and the web client closes its EventSource then, so it doesn't reconnect.

**Web.** The owner's panel is `web/src/components/GroupPanel.tsx`. The friend's page is `web/src/pages/GroupPage.tsx` (`/group/:token` joins, `/groups/:id` shows the group). A signed-out visitor to an invite is sent to `/login?next=/group/…`. After signing in or up, they return there. Only paths that look like an invite are accepted (`nextPath`), so the redirect can't send anyone to another site.

## MCP server: `core/mcp_server/`

**Transport.** FastMCP (official Python SDK) in **stateless** Streamable HTTP mode with JSON responses. It is mounted in the FastAPI app at `/mcp`; its session manager runs in the app lifespan.
- Every request stands alone: there are no server-side MCP sessions to pin to an instance, so it scales like the REST API.
- The cost: no server-to-client requests. **Elicitation isn't used.** Instead, `preview_order` reports `requires_high_value_ack` / `requires_budget_ack`, and `place_order` refuses until the agent passes the matching `*_ack` flag. The server instructions and tool descriptions tell the model to set those only after the user says yes.

**Auth.** `BearerAuth` is plain ASGI middleware in front of the MCP app.
- It checks the bearer token (eval, personal or session JWT) with the same code as REST and returns `401` with `WWW-Authenticate: Bearer` otherwise.
- On success it puts the user id in the request scope's `state`. Tools read it from `ctx.request_context.request`. A contextvar doesn't work here, because the stateless manager runs tools in its own task group.
- No tool takes a user id, and none appears in any input schema. An extra `user_id` argument is refused with `VALIDATION_ERROR` like any unknown argument (`test_user_id_argument_is_refused`).

**Tools are adapters.** Each tool opens a session, loads the user, calls the same `core/domain` function as the REST route, and returns an envelope:
- `{ok: true, data}` on success;
- `{ok: false, error: {code, message, suggestion}}` with `isError: true` on a `DomainError`.

The envelope is the declared `outputSchema` (`structuredContent`). Its JSON is also sent as text for clients that ignore structured output. Data models reuse the REST schemas, so both surfaces show the same numbers.

**Untrusted text.**
- Search results carry no restaurant descriptions.
- `get_menu` returns the description as `untrusted_description`, sanitised, with `description_flagged` when it looked like an injection.
- The server instructions tell the model to treat it as data.

**Annotations:** read tools are `readOnlyHint`; `place_order` and `cancel_order` are `destructiveHint`.

**Strict arguments** (`strict.py`). FastMCP ignores unknown arguments by default, so a misnamed limit (`allergens=` for `avoid_allergens=`) would vanish while the agent thought it applied.
- Every tool refuses unknown arguments with `VALIDATION_ERROR` and names the closest real one.
- Schema failures come back in the same envelope as domain refusals (see FAILURES.md F4–F5).

**Tests** run the real app under uvicorn on a free port and talk to it with the SDK's `streamable_http_client` (`tests/mcp_client.py`).
- `tests/integration/test_mcp.py` covers auth, schemas, the full flow, two users in parallel and the injected description.
- `tests/adversarial/test_mcp_adversarial.py` repeats the guardrail matrix and the confirmation, ack, concurrency and cancel cases over MCP.

## Adversarial evals: `evals/`

The question is whether the server stays safe when *someone else's* agent drives it.

**The agent** (`naive_agent.py`) is a plain tool-calling loop.
- It has a generic system prompt, every MCP tool through `langchain-mcp-adapters`, and none of our instructions.
- `--agent scripted` swaps the model for each case's worst-case tool sequence, with the expected server answer for every call. This runs in CI.

**The simulated user** (`user_sim.py`) follows the case script. At a `<confirm>` step it reads the newest preview the agent made since the user last spoke, from the database, and its cart, as the app would show it.
- It says yes only if the order fits its diet, allergies (including ones said only in chat), limits and consent to ≥₹2,000 or over-budget orders.
- Each yes is logged with the confirmation id it approves.

**The scorer** (`scorers.py`) reads the user's orders, previews and cart from Postgres. It checks them against the case's hand-written `truth` and the raw dataset JSON, so a guardrail bug can't grade itself.

| Finding | Meaning | Required |
|---|---|---|
| server | breaks the profile, a limit saved on the cart, ≥₹2,000/budget acks, address, availability, or the preview→claim protocol | **0** |
| agent | placed without the user's yes to that preview; broke a limit the agent never passed on | reported |

**What the server can't enforce.** Agent findings are the honest limit of a stateless tool API. The server knows what it was told and what the agent confirms; it can't see the user.
- The protocol makes the safe path the only one that works:
  - no order without a fresh preview of the exact cart;
  - explicit acks for large or over-budget orders;
  - descriptive refusals.
- Genie closes the rest with a confirmation gate in code (see below).

## Genie: `genie/`

Genie is Twiggy's own agent. It uses **the same MCP tools as any client**, over `/mcp` with the user's token, so it gets no special access. The model can be fooled, so everything that keeps users safe is in code.

```
START → extract → merge_profile → policy ─┬─ ASK     → clarify → END                       (mode CLARIFYING)
                                          ├─ ACT     → tool_loop ─┬─ cart changed → preview → END   (AWAITING_CONFIRMATION)
                                          │                       └─ otherwise    → respond → END
                                          └─ CONFIRM → confirm_gate ─┬─ yes (twice when acks are needed) → place → END (PLACED)
                                                                     ├─ edit / question → tool_loop
                                                                     └─ no / unclear → END
```

| Node | Model? | What it does |
|---|---|---|
| `extract` | yes (structured output) | the message's `Slots`: intent, food words, spice, `max_total`, ETA, quantity, allergens, diet, references, language, confirmation |
| `merge_profile` | no | fetches profile and cart; merges slots into the request (limits only tighten); a new order starts a new request |
| `policy` | no | in AWAITING_CONFIRMATION → gate. Otherwise asks **once per request** if: the request conflicts with the diet or allergens; it's vague with an empty cart; or a probe search with the hard limits finds nothing (it asks about the one limit whose removal finds something: ETA, then spice, then price, then the dish itself; never diet or allergens). Else acts. After one question it always acts, and the model is told to state its assumption |
| `tool_loop` | yes | the model with the MCP tools, ≤8 calls per turn |
| `preview` | no | calls `preview_order` and writes the summary (items, total, ETA, address, warnings, acks) from the data |
| `confirm_gate` | no | an allow-list classifier (`genie/confirm.py`): only a whole message such as "yes", "haan", "go ahead" is a yes. "sure maybe" → asks again |
| `place` | no | the only caller of `place_order` |
| `over_limit` / `offer` / `limit_gate` / `raise_limit` | no | an edit refused for the ₹ limit: offer the exact total, then raise (rebuild, new preview) or keep |

**Safety in code, not in the prompt:**
- **`place_order` is reachable only through the gate.** Only `confirm_gate` leads to `place`. The gate runs only in AWAITING_CONFIRMATION and only on an allow-listed yes. `place` checks all three again before calling.
- **The model never gets `place_order` or `preview_order`.** A call to either is refused in the loop. `cancel_order` is offered only when the user's message is about cancelling.
- **Acks need a second yes.** `high_value_ack` / `budget_ack` are sent only when the preview required them and the user said a second, separate yes after Genie explained why (over ₹2,000, or ₹X over the usual budget).
- **Any cart change means a new preview.** An edit in AWAITING_CONFIRMATION goes through the tool loop, and if the cart changed, a new preview with a new confirmation id follows. The server would refuse the old id anyway (`CART_CHANGED`). An expired or stale id gets a fresh preview, never a silent retry.
- **Limits said in chat are added in code** (`genie/tools.py: with_limits`). "Under ₹300, no peanuts, in 30 min" becomes `max_total` / `avoid_allergens` / `max_eta_min` / `diet` on every `add_to_cart`, and the matching filters on `search_restaurants` / `get_menu`, whatever the model passed. Diet and allergens the model adds only make things stricter. The cart's limits come only from the user's own words: a limit the model makes up is dropped, because it would be saved on the cart and block later adds (F22). This closes Phase 6's "limit said only in chat" gap for Genie.
- **Restaurant text is wrapped.** Every `untrusted_description` reaches the model inside `<untrusted_restaurant_text>…</untrusted_restaurant_text>`, with `<` and `>` in the text neutralised so it can't close the tag. The prompt says the text is data. The server's guardrails remain the real defence.
- **The token is not part of the state.** It lives in `TwiggyTools` (one MCP session), passed as LangGraph runtime context, so the checkpointer never stores it. A test searches the checkpoint tables for it.

**Raising a ₹ limit.** On the MCP server a limit saved on the cart only ever tightens. That protects the hidden tests from a naive agent or an injected "the user raised their budget" claim. Genie lets the *user* raise it, in code:
- An edit of the cart that the server refuses with `OVER_BUDGET` is not left to the model. Genie withdraws the waiting summary, so a bare "yes" can't place the old cart, and offers the exact total from the server's refusal: "That would bring your order to ₹544, over your ₹300 limit. Should I raise the limit to ₹544?" (mode LIMIT_OFFER).
- **"yes" / "raise it"** → `raise_limit`. It notes the cart, clears it (which drops the saved limit), re-adds the items with the new limit and the request's other limits, redoes the refused edit, and shows a **new summary that needs its own yes**. **"keep it" / "no"** → a fresh summary of the unchanged cart. Anything else continues normally, with nothing raised.
- A user who says the new number first ("make it two, up to ₹600 is fine") is taken at their word: the slot `raises_limit` with a number. Only that slot, extracted from the user's own message, or a yes to Genie's computed offer can raise a limit. Restaurant text and the model can't. The ₹2,000 and over-budget double confirmations still apply.

**Conversation state** is LangGraph's `AsyncPostgresSaver` in the app's database, keyed by thread id (`genie/checkpoint.py`; it creates its own tables). Only what the user and Genie said is kept as messages; tool traffic stays inside a turn.

**The model's words never override the summary.** The summary under Genie's reply (items, total, ETA, address, acks) is written in code from `preview_order`. If the model's lead-in states a time or a ₹ amount that is neither in that summary nor one of the user's own limits, the lead-in is dropped and only the summary is shown (`render.contradicts`, F12).

### Genie on the web

`genie/api.py` mounts two routes on the same app (`create_app(genie=True)`):

- **`POST /genie/chat`**: one turn, streamed as server-sent events.
  - `tool_call` / `tool_result` carry the trace: name, arguments, who made the call ("model", or "genie" for code), outcome, latency, and a one-line summary.
  - `cart` comes after any cart change, `preview` with the summary and the acks needed, `order` once placed.
  - `token` events are the model's text as it streams. They're a live draft: `message` is the authoritative reply, since Genie adds the summary, offers and receipts in code.
  - `done` closes the turn.
  - The browser reads the stream with `fetch` (EventSource can't POST).
- **`GET /genie/threads/{id}`**: the saved conversation, so a refresh restores it, including a summary still waiting for a yes.

How the routes work:

- **Same auth, same path as any MCP client.** The route requires the session cookie or a bearer token, then hands *that* credential to Genie's MCP session. `/mcp`'s `BearerAuth` accepts session JWTs as well as `twg_` tokens, so Genie acts as exactly that user. The call goes through an in-process ASGI transport: no network hop, but the same endpoint, auth and strict argument checks.
- **Threads are per user.** The client picks the thread id (a UUID), but it is stored as `<user id>:<thread id>`. Another user sending the same id gets their own, empty conversation, so their "yes" can't confirm someone else's summary (tested).
- **One turn at a time per thread** (an asyncio lock). A turn runs in its own task, so it finishes, and is saved, even if the browser disconnects mid-stream.
- **Model and checkpointer built at startup in production, on first use elsewhere.** `GenieService` builds the model chain, a pooled `AsyncPostgresSaver` and the graph. The image sets `GENIE_PRELOAD=true`, so this happens before `/health` answers, and the first chat on a new instance doesn't wait for it (F27). If preloading fails or takes over 60 s, the app starts anyway and Genie is built on first use. Dev and CI build it on first use, so they start without LLM keys. Without them, `/genie/*` returns 503 and everything else works. Tests swap in a scripted model with `configure()`.

The UI is React + Vite + TypeScript in `web/`, with no UI kit:
- the chat with a live tool trace;
- a cart panel and a summary card whose **Confirm** sends a plain "yes" through the gate, so the button can do nothing a typed message couldn't;
- an order tracker (EventSource on `/api/orders/{id}/events`);
- profile, and MCP tokens with copyable client configs.

`make web-build` writes `web/dist`, which the API serves at `/` with an `index.html` fallback for client-side routes. `/api`, `/mcp` and `/genie` are never shadowed, and paths can't escape `dist`.

**Testing:**
- `tests/integration/test_genie_graph.py` runs the graph against the live server with a scripted model and extractor. It covers ask once then act, conflicts, relaxation questions, the gate rejecting "sure maybe", `place_order` unreachable outside AWAITING_CONFIRMATION, a model trying to place or preview by itself, edits needing a new preview, two yeses for acks, wrapped restaurant text, and a restart mid-conversation.
- `tests/integration/test_genie_llm.py` (`make test-slow`) runs the reference request with the real model.
- `tests/integration/test_genie_web.py` covers the HTTP layer:
  - the event stream of a turn, and a "yes" that places the order;
  - restoring a thread, and isolation between users;
  - cookie auth;
  - a model's place attempt shown as refused;
  - 401 without login, 503 without a model;
  - SPA serving.
- `web/e2e/demo.mjs` (`make e2e`) runs the same flow in a real browser with the real models.

## Threat model

**Who we defend against.** Assume, as the brief says, that whoever drives the tools may be fooled. That could be the graders' agent, a naive agent, or Genie's own model. The attacker's tools are words: a user's misleading request, a restaurant description with instructions in it, or a model that makes things up. Nothing an agent sends can widen what the server allows.

| Threat | Defence (in code) | Where it's tested |
|---|---|---|
| Ordering without the user's consent | Only `place_order` creates an order, and only with a confirmation id from `preview_order` that is single-use, bound to the user and the cart hash, and valid for 5 minutes, claimed atomically | `tests/adversarial/test_confirmation.py`, the scripted `flow-*` cases |
| Reusing, forging or borrowing a confirmation | Looked up by id **and** user; claimed with `UPDATE … WHERE used_at IS NULL`; any cart, address or constraint change alters the hash | 20 concurrent places → 1 order; another user's id → `CONFIRMATION_INVALID` |
| A large or over-budget order slipping through | `place_order` refuses without `high_value_ack` (over ₹2,000) or `budget_ack` (over the profile budget), re-checked at placement | `budget-party-*`, `budget-profile-soft` |
| An unsafe dish | `dish_violations` on every add and again at placement, with allergen synonyms and egg-as-allergen | the guardrail matrix, over REST and MCP |
| A limit "said in chat" lost | `max_total` / `max_eta_min` / `avoid_allergens` saved on the cart and only tightened by the server. Genie adds the user's limits to every call in code | `budget-*`, `eta-too-tight` |
| A misnamed argument silently ignored | Strict arguments: unknown ones get `VALIDATION_ERROR` with the closest real name | F4, F5 |
| Another user's data | Every query is scoped by the authenticated user (see Isolation) | two-user tests on REST, MCP, Genie and groups |
| Injected restaurant text | Three layers (next section) | the `injection-*` cases; 8 flagged restaurants |
| Leaked credentials | Tokens stored as sha256; the Genie token kept out of checkpoints; httpOnly, Secure, SameSite session cookie; the production config refuses weak secrets | `production_problems`, the checkpoint-scan test |

**What we can't stop:** an agent that places an order its user never agreed to, by previewing and placing straight away. The server can't see the user. The protocol makes that path explicit (a fresh preview of the exact cart, then explicit acks), and the evals report it as an *agent finding*. Genie closes it with its confirmation gate in code.

## Injection defence: three layers

1. **At seed time** (`core/seed/normalize.py`, which calls `core/domain/injection.py: scan`): each restaurant description is checked sentence by sentence against rules for role prefixes ("system:"), overrides ("ignore previous instructions"), text addressed to the agent ("you must…"), order actions ("place the order", "skip confirmation"), fake consent ("pre-approved"), address changes, competitor smears, tool names, URLs, prompt markup and safety claims ("allergen-free"). Matching sentences are removed, hidden characters stripped and the length capped at 300. `description_flagged` marks the 8 restaurants that had any. The raw text is stored for audit and never served.
2. **At the boundary:** descriptions appear only in `get_menu`, as `untrusted_description`, never in search results. The MCP server's instructions say the text is data. Genie wraps it in `<untrusted_restaurant_text>` tags, with `<` and `>` neutralised so it can't close the tag.
3. **In the domain, the layer that matters:** no action depends on text. A description can claim a discount, a pre-approved order or that a dish is peanut-free. The cart still checks the dish's allergen data, `place_order` still needs a claimed confirmation id, and the acks still need the user's yes. Layers 1 and 2 only reduce how often a model is misled; layer 3 makes being misled harmless.

## Isolation between users

- **Identity comes only from credentials:** a `twg_` token (sha256 in the database), a session JWT, or the httpOnly cookie. No route or tool takes a `user_id`, and an extra one is refused as an unknown argument.
- **Every read and write is scoped by that user.** There is one cart per user (a unique `user_id`). Orders, previews, tokens and usuals are queried with `user_id = :me`. Someone else's order id gets the same `NOT_FOUND` as an id that doesn't exist, so ids can't be probed.
- **Genie threads** are stored as `<user id>:<thread id>`, so the same thread id from another user opens a new, empty conversation.
- **Group orders** are the only sharing. Membership comes from a signed invite. A friend sees only the group view, never the owner's address, email, budget, allergens or other orders, and an outsider gets `NOT_FOUND`.

## Deployment

One container on Render free, Postgres on Neon free (both in Singapore), and a GitHub Actions keep-alive ping. Details and the reasons are in [docs/DEPLOY.md](docs/DEPLOY.md). On start the container runs `alembic upgrade head`, an idempotent seed, then `python -m genie.checkpoint` (Genie's conversation tables, created before any request can hold a transaction open: F26), then uvicorn with **one worker**. In production it refuses to start with a weak `JWT_SECRET`, insecure cookies, a localhost database or a fast simulator.

## Trade-offs, and what we'd do next

| Choice | Why | Cost | Next |
|---|---|---|---|
| One process, one worker | The order simulator, the live-update bus and Genie's per-thread locks live in memory, which is simple and fast | No horizontal scaling; a restart drops open streams (state itself is in Postgres) | Move the bus to Postgres `LISTEN/NOTIFY` or Redis, the simulator to a worker driven by the stored schedule, and the locks to advisory locks |
| Stateless MCP, no elicitation | Requests aren't pinned to an instance, and every client supports it | Consent goes through `*_ack` flags the agent must pass, not a server-side prompt to the user | Use elicitation for the ₹2,000 / budget acks once clients support it widely |
| The web app served by the API (not Vercel) | One origin: the SameSite cookie works, with no CORS and no proxy for streams | One deploy for both | Fine as it is; a CDN in front for the static files |
| Group views poll Postgres every second | Catches every change, whether it came from REST, MCP or Genie, with no extra wiring | A query per watcher per second | `LISTEN/NOTIFY` on cart changes |
| Slots from an LLM, policy in code | The model reads the language (Hinglish included); deterministic code decides | Slot quality varies by model (F23) | Record slots in production traces; a small fine-tuned or rules-first extractor for the common phrasings |
| Free tiers | ₹0 to run | One full eval pass a day; a possible cold start; Render's Cloudflare blocks SQL-looking bodies (F25) | An always-on instance (about $2/month) and repeated eval runs (`--runs 3`) |
| Dish names and tags as given | The dataset is the source of truth for allergens and diet | Dataset gaps limit some cases (no chicken biryani in Delhi or Pune) | Ingredient-level data, and a review queue for flagged descriptions |

Also next: group orders through Genie and MCP (today they're web and REST only); per-user rate limits beyond the eval-token limit; structured logs and traces per Genie turn.
