#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ "${1:-}" = "--build" ] || [ ! -f web/dist/index.html ]; then
    (cd web && npm ci --cache ../runs/npm-cache && npm run build)
fi
uv sync --project shopflow-order-service --frozen
cd devpilot
exec uv run --frozen python -m devpilot.web.server
