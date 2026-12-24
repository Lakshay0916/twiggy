# Twiggy in one container: the API, the MCP server (/mcp), Genie (/genie), the order
# simulator, and the web app (built here, served by the API at /). One process on purpose:
# the simulator, the live-update bus and Genie's per-conversation locks live in memory, so
# run exactly one instance with one worker. See docs/DEPLOY.md.

# ---- the web app
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# ---- the Python app
FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
WORKDIR /app

# dependencies first (cached unless the lock file changes), without dev tools
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY alembic.ini ./
COPY core/ core/
COPY genie/ genie/
COPY evals/ evals/
COPY scripts/start.sh scripts/start.sh
RUN uv sync --locked --no-dev

# the dataset is baked in, so starting never depends on the download
RUN python -c "from pathlib import Path; from core.config import Settings; \
from core.seed.load_dataset import download_dataset; s = Settings(); \
download_dataset(s.dataset_url, Path(s.dataset_dir))"

COPY --from=web /web/dist web/dist

RUN useradd --create-home --uid 10001 twiggy && chown -R twiggy /app
USER twiggy

ENV APP_ENV=production \
    COOKIE_SECURE=true \
    GENIE_PRELOAD=true \
    PORT=8000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health', timeout=4)"
CMD ["sh", "scripts/start.sh"]
