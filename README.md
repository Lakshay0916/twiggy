# Twiggy × Genie

The Twiggy Commerce API, a remote MCP server (`/mcp`), and Genie, Twiggy's web ordering agent.

> Work in progress. Design: [ARCHITECTURE.md](ARCHITECTURE.md). Dataset findings: [docs/DATA_NOTES.md](docs/DATA_NOTES.md).

## Local setup (Anaconda + uv)

```bash
conda create -n twiggy python=3.12 -y
conda activate twiggy
pip install uv
export UV_PROJECT_ENVIRONMENT=$CONDA_PREFIX   # install into the conda env
uv sync --inexact                             # --inexact keeps conda's own packages
cp .env.example .env
docker compose up -d --wait                   # Postgres 16 on localhost:5434 (prod: Neon)
make migrate                                  # alembic upgrade head
make seed                                     # download the dataset if missing, then load 120 restaurants / 3,000 dishes
make run                                      # http://localhost:8000/docs
make check                                    # ruff + mypy + pytest
```

The `make` targets set `UV_PROJECT_ENVIRONMENT` to the `twiggy` conda env automatically. CI uses plain uv.
Tests create and seed their own `twiggy_test` database.

## Getting a test token

`POST /api/eval/token` creates a **fresh** user with the given profile and returns a bearer token for the MCP server (valid for 7 days).

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"jain","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"twg_..."}
```

| Field | Values |
|---|---|
| `diet` | `veg`, `jain`, `eggetarian`, `nonveg` (also accepts `vegetarian`, `non-veg`) |
| `allergens` | `peanut`, `tree_nut`, `dairy`, `gluten`, `egg`, `soy`, `shellfish`; synonyms such as `groundnut`, `milk`, `wheat` and `nuts` are normalised |
| `city` | `Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, `Pune` |
| `budget` | optional, in rupees. A soft cap: going over it needs explicit confirmation |

The user's delivery address is the city centroid. The endpoint is rate-limited per IP (300/hour) and can be turned off with `EVAL_TOKEN_ENABLED=false`.

## REST API (so far)

| Method | Path | Auth |
|---|---|---|
| POST | `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout` | – (sets an httpOnly session cookie) |
| GET / PUT | `/api/profile` (diet, allergens, default budget, address) | cookie or bearer |
| GET | `/api/cities`, `/api/localities?city=` | – |
| POST / GET / DELETE | `/api/tokens` (personal MCP tokens, the raw token is shown once) | cookie or bearer |
| POST | `/api/eval/token` | – |
| GET | `/api/restaurants` (search in your city and delivery radius) | cookie or bearer |
| GET | `/api/restaurants/{id}/menu` (only dishes safe for you; `include_unavailable=true` shows blocked ones with the reason) | cookie or bearer |

Cart routes (always your own cart; there is no cart id):

| Method | Path | Body |
|---|---|---|
| GET | `/api/cart` | – (items, totals, ETA, budget status, warnings) |
| POST | `/api/cart/items` | `dish_id`, `qty` (1–20), optional `diet`, `avoid_allergens`, `max_total`, `max_eta_min`, `replace_cart` |
| PATCH | `/api/cart/items/{dish_id}` | `qty` (0 removes) |
| DELETE | `/api/cart/items/{dish_id}` | – |
| DELETE | `/api/cart` | – (empties the cart and drops its constraints) |

Checkout and orders:

| Method | Path | Notes |
|---|---|---|
| POST | `/api/checkout/preview` | re-checks the cart; returns the summary and a single-use `confirmation_id` (valid 5 min) |
| POST | `/api/orders` | `confirmation_id`, `high_value_ack`, `budget_ack`. Only after the user explicitly confirms |
| GET | `/api/orders`, `/api/orders/{id}` | your orders; status, timeline, ETA remaining |
| POST | `/api/orders/{id}/cancel` | only while `PLACED` or `ACCEPTED` |
| GET | `/api/orders/{id}/events` | server-sent events, one per status change |

End-to-end demo (REST only), with a fast lifecycle:

```bash
SIM_SPEED=60 make run                 # one simulated minute per second
python scripts/demo_flow.py           # eval token -> search -> add -> preview -> place -> track
```

Constraints sent with an add are saved on the cart and only ever tighten. `max_total` is a hard cap on the total; the profile budget is a soft cap (see [ARCHITECTURE.md](ARCHITECTURE.md)).

Search parameters (all optional; your profile's diet and allergens always apply):
`q`, `cuisine`, `diet`, `veg_only`, `max_price` (per dish, rupees), `min_rating`, `max_eta_min`,
`spice_min` / `spice_max` (0–5), `avoid_allergens` (repeat or comma-separate), `open_now` (default `true`),
`only_matching`, `limit` (1–50).
Restaurants with no dish that fits are ranked last, each with a `no_match_reason` (e.g. "Of 25 dish(es): 14 not allowed on a veg diet; 4 contain peanut; 7 cost more than ₹300."). Pass `only_matching=true` to drop them.

```bash
curl -G http://localhost:8000/api/restaurants -H "Authorization: Bearer $TOKEN" \
  -d spice_min=4 -d veg_only=true -d max_price=300 -d max_eta_min=30 -d avoid_allergens=peanut
```

Errors always use this shape: `{"error": {"code", "message", "suggestion"}}`.
