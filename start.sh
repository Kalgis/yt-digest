#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

PORT="${YT_DIGEST_PORT:-8000}"
HOST="${YT_DIGEST_HOST:-127.0.0.1}"

if [[ "${1:-}" == "--tailscale" ]]; then
  export YT_DIGEST_ALLOW_TAILSCALE=1
  if command -v tailscale >/dev/null 2>&1; then
    tailscale serve --bg "$PORT" || true
  fi
fi

PYTHON_BIN=".venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="python3"
fi

exec "$PYTHON_BIN" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
