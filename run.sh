#!/bin/sh
# Starts the web app and the background worker. Needs: docker compose up -d
set -e
cd "$(dirname "$0")"
command -v uv >/dev/null || { echo "Please install uv first: brew install uv"; exit 1; }
[ -f .env ] || { cp .env.example .env; echo "Made .env from .env.example. Add your keys there (it also works without them)."; }
uv sync --quiet
uv run python -m app.db || { echo "Cannot reach the database. Run: docker compose up -d"; exit 1; }
uv run python -m app.worker &
WORKER=$!
trap 'kill $WORKER 2>/dev/null' EXIT INT TERM
echo "Open http://127.0.0.1:8000"
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
