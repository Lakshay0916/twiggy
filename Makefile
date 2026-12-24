# Local dev uses the Anaconda env `twiggy` (Python 3.12); uv installs into it.
#   conda create -n twiggy python=3.12 && conda activate twiggy && pip install uv
CONDA_ENV ?= twiggy
CONDA_PREFIX_DIR ?= $(shell conda run -n $(CONDA_ENV) python -c "import sys; print(sys.prefix)")
export UV_PROJECT_ENVIRONMENT := $(CONDA_PREFIX_DIR)

DATASET_URL ?= https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip

.PHONY: sync db data profile migrate seed run lint typecheck test test-slow cov check eval eval-scripted eval-run genie \
	web-install web-dev web-build web-test e2e e2e-usual e2e-voice e2e-suggestions e2e-groups docker-build docker-up docker-down

sync:
	uv sync --inexact

db:
	docker compose up -d --wait

data:
	mkdir -p data/raw
	curl -sSL -o data/raw/dataset.zip "$(DATASET_URL)"
	cd data/raw && unzip -o -q dataset.zip

profile:
	uv run python -I scripts/profile_dataset.py data/raw/twiggy_genie_v1

migrate:
	uv run alembic upgrade head

seed:
	uv run python -m core.seed.load_dataset --download

run:
	uv run uvicorn core.app:app --reload --port 8000

lint:
	uv run ruff check .

typecheck:
	uv run mypy core genie tests evals

test:
	uv run pytest -m "not slow"

# real model calls (needs LLM_API_KEY / LLM_MODEL); uses the provider's quota
test-slow:
	uv run pytest -m slow

cov:
	uv run pytest -m "not slow" --cov=core --cov-report=term
	uv run coverage report --include="core/domain/*" --fail-under=80

check: lint typecheck test

# Phase 6: a naive external agent against /mcp, scored from the database
eval:
	uv run python -m evals.naive_agent --suite adversarial

eval-scripted:
	uv run python -m evals.naive_agent --suite adversarial --agent scripted

# Phase 9: the eval (task success, violations, tool calls, latency, tokens, cost)
#   make eval-run AGENT=genie SUITE=all RUNS=3
AGENT ?= genie
SUITE ?= sample
RUNS ?= 1
# On macOS, caffeinate stops idle sleep during the run: the app's clock follows real time, so
# a nap expires a 5-minute confirmation mid-conversation (FAILURES.md F15). A closed lid,
# or idling on battery, sleeps the Mac anyway (F17): keep it open and plugged in.
KEEP_AWAKE := $(shell command -v caffeinate >/dev/null 2>&1 && echo "caffeinate -dims")
eval-run:
	$(KEEP_AWAKE) uv run python -m evals.run --agent $(AGENT) --suite $(SUITE) --runs $(RUNS)

# Phase 7: talk to Genie in the terminal (app in-process, clock at 13:00 IST)
genie:
	uv run python -m genie.cli --at 13:00

# Phase 8: the web app (React + Vite in web/). `make web-dev` runs Vite on :5173 and proxies
# /api, /genie and /mcp to `make run` on :8000. `make web-build` builds web/dist, which the
# API then serves itself at /.
TWIGGY_URL ?= http://localhost:8000

web-install:
	cd web && npm ci

web-dev:
	cd web && npm run dev

web-build:
	cd web && npm run build

# the web app's own unit tests (voice text helpers), in Node
web-test:
	cd web && npm test

# The production container, locally (docs/DEPLOY.md): Postgres + the app on http://localhost:8080
docker-build:
	docker compose --profile app build app

docker-up:
	docker compose --profile app up -d --build --wait

docker-down:
	docker compose --profile app down

# Browser end-to-end run with real models; the server must be up (SIM_SPEED=20 to see the
# order move). Saves screenshots to docs/screens/.
e2e:
	cd web && TWIGGY_URL=$(TWIGGY_URL) node e2e/demo.mjs

# Phase 10: "your usual" in the browser (gives the new account a usual, then orders it)
e2e-usual:
	cd web && TWIGGY_URL=$(TWIGGY_URL) node e2e/usual.mjs

# Phase 11: a full order by voice, spoken "yes" included (the mic is scripted in headless Chromium)
e2e-voice:
	cd web && TWIGGY_URL=$(TWIGGY_URL) node e2e/voice.mjs

# Phase 11: the chat's opener and Genie's suggestion (live Open-Meteo weather)
e2e-suggestions:
	cd web && TWIGGY_URL=$(TWIGGY_URL) node e2e/suggestions.mjs

e2e-groups:
	cd web && TWIGGY_URL=$(TWIGGY_URL) node e2e/groups.mjs
