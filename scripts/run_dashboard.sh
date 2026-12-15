#!/usr/bin/env bash
# macOS/Linux counterpart of run_dashboard.bat: the FastAPI service (:8765) and the
# Next.js dashboard (:3001), WITHOUT the trading bot. The bot (python -m bot.main)
# runs on the Windows PC only (see BOT_HOST in .env.example). Ctrl-C stops both.
# API_PORT / DASH_PORT move them (the API's CORS list only allows :3001, so a
# different DASH_PORT is for smoke tests).
#
# One-time setup:
#   uv venv .venv --python 3.12 && uv pip install -r requirements.txt
#   (cd dashboard && npm ci)
set -euo pipefail
cd "$(dirname "$0")/.."
api_port="${API_PORT:-8765}"
dash_port="${DASH_PORT:-3001}"
export NEXT_PUBLIC_API_BASE="${NEXT_PUBLIC_API_BASE:-http://127.0.0.1:$api_port}"

.venv/bin/python -m uvicorn api.main:app --host 127.0.0.1 --port "$api_port" &
api=$!
(cd dashboard && exec npx next dev -p "$dash_port") &
web=$!
trap 'kill "$api" "$web" 2>/dev/null; wait 2>/dev/null' EXIT INT TERM

echo "Dashboard:     http://localhost:$dash_port"
echo "API (JSON):    http://127.0.0.1:$api_port"
wait
