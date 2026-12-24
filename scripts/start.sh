#!/bin/sh
# Container entry point: migrate, seed (idempotent), then serve on the platform's $PORT.
set -e

echo "migrating the database"
alembic upgrade head

if [ "${SEED_ON_START:-1}" = "1" ]; then
    echo "seeding the catalogue (idempotent)"
    python -m core.seed.load_dataset
fi

echo "preparing Genie's conversation tables"
python -m genie.checkpoint

# one worker: the order simulator and live updates run inside this process
exec uvicorn core.app:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --workers 1 \
    --proxy-headers \
    --forwarded-allow-ips '*'
