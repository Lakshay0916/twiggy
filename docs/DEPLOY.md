# Deploying Twiggy

One container runs everything: the REST API, the MCP server (`/mcp`), Genie (`/genie`), the
order simulator and the web app (served at `/`). A Postgres database sits next to it.

```
browser / MCP client ──HTTPS──▶ container (uvicorn, 1 worker) ──▶ Postgres (Neon)
                                 ├─ /api, /mcp, /genie, /health
                                 ├─ web app (web/dist) at /
                                 └─ order simulator (in-process)
```

## Why one container, one instance, one worker

- **The web app is served by the API, on the same origin.** The session is an httpOnly cookie with `SameSite=Lax`. If the web app were on another domain (say Vercel), its API calls would be cross-site, and the browser wouldn't send that cookie. One origin also means no CORS setup. (The plan said Vercel; this is a deliberate change.)
- **Several things live in memory:** the order simulator, the bus that pushes live status updates, and Genie's one-turn-at-a-time lock per conversation. Two workers or two instances would each run a simulator and miss each other's updates. So run **exactly one instance with `--workers 1`** (`scripts/start.sh` does this). The orders, carts and conversations themselves are in Postgres, so a restart loses nothing.

## What the container does on start

`scripts/start.sh`:
1. `alembic upgrade head` (safe to repeat);
2. seeds the catalogue from the dataset baked into the image (an idempotent upsert; set `SEED_ON_START=0` to skip it);
3. `python -m genie.checkpoint`: creates Genie's conversation tables before any traffic arrives. It waits at most 90 s; if the database is busy it lets Genie finish the setup on first use (F26);
4. `uvicorn core.app:app --workers 1 --proxy-headers` on `$PORT`. With `GENIE_PRELOAD=true` (the image default), the app builds Genie before `/health` answers, so the first chat on a new instance doesn't wait for it (F27). On Render free, requests made during the switch to a new instance can still wait or time out for up to a minute. We measured one 40 s timeout and one 16.7 s reply; after that, about 0.15 s.

With `APP_ENV=production` (the image default), the app **refuses to start** if:
- `JWT_SECRET` is the dev default or shorter than 32 characters;
- `COOKIE_SECURE` is off;
- `DATABASE_URL` points at localhost;
- `SIM_SPEED` isn't 1.

## Environment variables

| Variable | Required | Value |
|---|---|---|
| `DATABASE_URL` | yes | `postgresql+asyncpg://USER:PASSWORD@HOST/DB?ssl=require` (Neon: take its connection string and change the scheme to `postgresql+asyncpg://`, and `sslmode=require` to `ssl=require`) |
| `JWT_SECRET` | yes | a random 32+ character string: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `COOKIE_SECURE` | set in the image | `true` |
| `APP_ENV` | set in the image | `production` |
| `PORT` | usually set by the platform | default 8000 |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_API_KEY_2`, `LLM_FALLBACK_MODELS`, `GROQ_API_KEY`, `GROQ_MODEL` | for Genie | the same as in `.env`. Without them the app runs, and only `/genie/*` answers 503 |
| `EVAL_TOKEN_ENABLED` | no | keep `true`: the graders' tests need `POST /api/eval/token` |
| `SEED_ON_START` | no | `1` (default) or `0` |
| `WEATHER_ENABLED`, `WEATHER_TTL_MIN` | no | `true`, `30`: weather-aware suggestions from Open-Meteo (free, no key; it is sent city centres only) |
| `GROUP_TTL_MIN` | no | `120`: how long a group-order invite link works |
| `PUBLIC_URL` | no | leave empty: invite links use the address the request came in on (the platform's `https://` host; `--forwarded-allow-ips '*'` in `scripts/start.sh` trusts its proxy). Set it only if the site has a custom domain the proxy doesn't pass on |
| `GROUP_POLL_SEC` | no | `1.0`: how often a live group view checks for changes |
| `GENIE_PRELOAD` | set in the image | `true`: build Genie at startup. If it fails, or takes longer than `GENIE_PRELOAD_TIMEOUT_SEC` (default `60`), the app starts anyway and Genie builds on first use |

Set secrets in the platform's dashboard. Never put them in the repo or the image (`.dockerignore` excludes `.env`).

## Try the production container locally

```bash
make docker-up        # builds the image, starts Postgres + the app → http://localhost:8080
make docker-down
```

If port 8080 is taken, pick another: `TWIGGY_APP_PORT=8088 make docker-up`. The first build takes a while (it downloads Node, Python and every dependency), and later builds reuse the cache.

It uses the production image and settings, with a local database and a throwaway JWT secret. Model keys come from your `.env` if it exists. (Browsers accept `Secure` cookies on `http://localhost`, so login works.)

## Hosting: choose on deploy day

We need a container that stays up, because of the order simulator, the live updates and the graders' tests. Free tiers change often, and comparison sites disagree, so check the provider's pricing page first. As of December 2026:

| Option | Cost | Catch |
|---|---|---|
| **Render** (free web service) | ₹0, no card | Sleeps after 15 min idle and takes about a minute to wake. The graders' first request could time out. Orders still move on correctly after waking, since the simulator works from timestamps. |
| **Fly.io** | about $2/month for a small always-on machine (a card is needed) | Small paid amount, but no sleeping. |
| **Railway** | about $5/month (trial credit first) | Paid after the trial. |
| **Koyeb** (free) | ₹0, card on file | One small instance; sources disagree on whether it sleeps. |
| **Oracle Cloud Always Free** | ₹0, card for verification | A VM: we'd run Docker, TLS and a reverse proxy ourselves. |

**Database: Neon free tier.** Postgres is fine, and its sleep on idle only adds a short delay to the first query.

**Chosen:** ₹0. Render free with Neon, plus a keep-alive ping so it doesn't sleep (below). An always-on paid instance (Fly.io, about $2/month) would remove the last risk, an occasional cold start when GitHub delays a scheduled ping.

## The ₹0 deploy: Render free + Neon free + a keep-alive ping

This is what Twiggy runs on. The container uses about 210 MB with Genie active (measured on 24 Dec 2026), so it fits in Render free's 512 MB.

1. **Database (Neon).** Create a free project in **Singapore** (AWS ap-southeast-1), next to the app. Copy its connection string and turn it into a `DATABASE_URL`: change `postgresql://` to `postgresql+asyncpg://`, and `sslmode=require` to `ssl=require`. Drop `channel_binding=require` if it's there; asyncpg doesn't take it. Use the **direct** connection, not the pooled one (no `-pooler` in the host name; turn off "Connection pooling" in Neon's Connect dialog). Neon's pooler runs PgBouncer in transaction mode, which breaks asyncpg's prepared statements.
2. **App (Render).** Go to Render → **New → Blueprint** → this GitHub repo. Render reads `render.yaml`: one free Docker web service in Singapore, health check `/health`, and a generated `JWT_SECRET`. It asks for the `sync: false` values. Enter `DATABASE_URL` from step 1, and the LLM settings copied from your `.env`. The first build takes several minutes. On start the container migrates and seeds the database by itself.
3. **Keep it awake (GitHub Actions).** Render free sleeps after 15 minutes without traffic and takes about a minute to wake. In the repo, go to **Settings → Secrets and variables → Actions → Variables** and add `TWIGGY_URL` = the Render URL (e.g. `https://twiggy.onrender.com`). `.github/workflows/keep-alive.yml` then pings `/health` every 5 minutes. One service awake all month uses about 744 of Render's 750 free hours, so don't add a second free service to the same Render workspace. GitHub can delay scheduled runs, so an occasional cold start is still possible.

Nothing in these steps puts a secret in the repo. Render stores the values you type into its dashboard.

## After deploying

1. `curl https://<host>/health` → `{"status":"ok"}`.
2. `curl -X POST https://<host>/api/eval/token -H 'content-type: application/json' -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru"}'` → `{"token": ...}`.
3. MCP Inspector against `https://<host>/mcp` with `Authorization: Bearer <token>`: list the tools and run a search.
4. Sign up in the web app, ask Genie for the reference request, confirm, and watch the tracker move.
5. Run the naive-agent adversarial suite against it: `uv run python -m evals.naive_agent --suite adversarial --base-url https://<host>` (its `DATABASE_URL` must be the production one, because the scorer reads the database).
