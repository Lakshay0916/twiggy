# Twiggy × Genie

Twiggy Commerce API + remote MCP server (`/mcp`) + Genie, the Twiggy web ordering agent.

> Work in progress. See `TWIGGY_BUILD_PLAN` phases. Dataset findings: [docs/DATA_NOTES.md](docs/DATA_NOTES.md).

## Local setup (Anaconda + uv)

```bash
conda create -n twiggy python=3.12 -y
conda activate twiggy
pip install uv
export UV_PROJECT_ENVIRONMENT=$CONDA_PREFIX   # make uv install into the conda env
uv sync --inexact                             # --inexact: don't remove conda's own packages
make data                                     # download + unzip the dataset into data/raw/
docker compose up -d --wait                   # Postgres 16 on localhost:5434 (prod: Neon)
make check                                    # ruff + mypy + pytest
```

`make` targets set `UV_PROJECT_ENVIRONMENT` to the `twiggy` conda env automatically.
CI uses plain uv (no conda).
