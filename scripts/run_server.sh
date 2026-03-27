#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -d .venv ]]; then
  /opt/homebrew/bin/python3.11 -m venv .venv
fi

source .venv/bin/activate

# Install dependencies only if missing.
if ! python - << 'PY'; then
import sys
try:
    import fastapi, uvicorn, openai, dotenv, httpx  # noqa: F401
except Exception:
    sys.exit(1)
sys.exit(0)
PY
  pip install -e .
fi

python -m agente_server.main
