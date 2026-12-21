# Local dev uses the Anaconda env `twiggy` (Python 3.12); uv installs into it.
#   conda create -n twiggy python=3.12 && conda activate twiggy && pip install uv
CONDA_ENV ?= twiggy
CONDA_PREFIX_DIR ?= $(shell conda run -n $(CONDA_ENV) python -c "import sys; print(sys.prefix)")
export UV_PROJECT_ENVIRONMENT := $(CONDA_PREFIX_DIR)

DATASET_URL ?= https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip

.PHONY: sync db data profile lint typecheck test check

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

lint:
	uv run ruff check .

typecheck:
	uv run mypy core

test:
	uv run pytest

check: lint typecheck test
