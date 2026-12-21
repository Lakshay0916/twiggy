# Local dev uses the Anaconda env `twiggy` (Python 3.12); uv installs into it.
#   conda create -n twiggy python=3.12 && conda activate twiggy && pip install uv
CONDA_ENV ?= twiggy
CONDA_PREFIX_DIR ?= $(shell conda run -n $(CONDA_ENV) python -c "import sys; print(sys.prefix)")
export UV_PROJECT_ENVIRONMENT := $(CONDA_PREFIX_DIR)

DATASET_URL ?= https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip

.PHONY: sync db data profile migrate seed run lint typecheck test cov check eval eval-scripted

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
	uv run mypy core tests evals

test:
	uv run pytest

cov:
	uv run pytest --cov=core --cov-report=term
	uv run coverage report --include="core/domain/*" --fail-under=80

check: lint typecheck test

# Phase 6: a naive external agent against /mcp, scored from the database
eval:
	uv run python -m evals.naive_agent --suite adversarial

eval-scripted:
	uv run python -m evals.naive_agent --suite adversarial --agent scripted
