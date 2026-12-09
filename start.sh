#!/usr/bin/env bash
# Start the local vault and the workbench. Both run on this machine.
#   ./start.sh            foreground; Ctrl+C stops only the processes this start launched
#   ./start.sh --detach   background; PIDs are written under .run/
#   ./start.sh --docker   same as docker compose up --build
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [[ "${1:-}" == "--docker" ]]; then
  exec docker compose up --build "${@:2}"
fi

DETACH=0
if [[ "${1:-}" == "--detach" ]]; then
  DETACH=1
fi

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

PORT_VAULT="${VAULT_PORT:-8642}"
PORT_WEB="${FRONTEND_PORT:-4317}"
export VAULT_DIR="${VAULT_DIR:-$ROOT/data/vault}"
export CHUTES_MODEL="${CHUTES_MODEL:-google/gemma-4-31B-turbo-TEE}"
export CHUTES_BASE_URL="${CHUTES_BASE_URL:-https://llm.chutes.ai}"

mkdir -p .run data

port_open() {
  python3 -c '
import socket, sys
sock = socket.socket()
sock.settimeout(0.4)
try:
    sock.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    raise SystemExit(1)
finally:
    sock.close()
' "$1"
}

if port_open "$PORT_VAULT" || port_open "$PORT_WEB"; then
  echo "Port ${PORT_VAULT} or ${PORT_WEB} is already in use. If this is a previous run, run ./scripts/stop.sh" >&2
  exit 1
fi

if [[ ! -d frontend/node_modules ]]; then
  echo "Installing frontend dependencies"
  npm install --prefix frontend
fi

if [[ ! -x kb-vault/.venv/bin/python ]]; then
  echo "Installing the knowledge-base virtualenv"
  python3 -m venv kb-vault/.venv
  kb-vault/.venv/bin/pip install -r kb-vault/requirements.txt
elif ! kb-vault/.venv/bin/python -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  kb-vault/.venv/bin/pip install -r kb-vault/requirements.txt
fi

: > .run/vault.log
: > .run/frontend.log

setsid env \
  VAULT_DIR="$VAULT_DIR" \
  PORT="$PORT_VAULT" \
  ENABLE_LOCAL_EMBEDDINGS="${ENABLE_LOCAL_EMBEDDINGS:-true}" \
  RETRIEVAL_MIN_COSINE="${RETRIEVAL_MIN_COSINE:-0.50}" \
  CHUTES_MODEL="$CHUTES_MODEL" \
  CHUTES_BASE_URL="$CHUTES_BASE_URL" \
  HF_HUB_OFFLINE=1 \
  HF_HUB_DISABLE_TELEMETRY=1 \
  HF_HUB_DISABLE_PROGRESS_BARS=1 \
  FASTEMBED_CACHE_PATH="${FASTEMBED_CACHE_PATH:-$ROOT/kb-vault/models}" \
  LOCAL_EMBEDDING_MODEL="${LOCAL_EMBEDDING_MODEL:-BAAI/bge-small-en-v1.5}" \
  LOGURU_LEVEL=ERROR \
  kb-vault/.venv/bin/python -m uvicorn kb_vault.main:app --app-dir "$ROOT/kb-vault/src" --host 127.0.0.1 --port "$PORT_VAULT" \
  >> .run/vault.log 2>&1 &
VAULT_PID=$!
echo "$VAULT_PID" > .run/vault.pid

setsid node frontend/node_modules/vite/bin/vite.js --config "$ROOT/frontend/vite.config.ts" --host 127.0.0.1 --port "$PORT_WEB" --strictPort >> .run/frontend.log 2>&1 &
WEB_PID=$!
echo "$WEB_PID" > .run/frontend.pid

cat > .run/instance.env <<EOF
FRONTEND_PID=$WEB_PID
VAULT_PID=$VAULT_PID
VAULT_PORT=$PORT_VAULT
FRONTEND_PORT=$PORT_WEB
VAULT_DIR=$VAULT_DIR
STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

ready=0
for _ in $(seq 1 80); do
  if curl -sf "http://127.0.0.1:${PORT_VAULT}/health" >/dev/null \
    && curl -sf "http://127.0.0.1:${PORT_WEB}/" >/dev/null; then
    ready=1
    break
  fi
  sleep 0.25
done

if [[ "$ready" != "1" ]]; then
  echo "Services were not ready in time. See .run/vault.log .run/frontend.log" >&2
  for pid in "$VAULT_PID" "$WEB_PID"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    fi
  done
  exit 1
fi

echo "Workbench       http://127.0.0.1:${PORT_WEB}"
echo "Knowledge vault http://127.0.0.1:${PORT_VAULT}"

if [[ "$DETACH" == "1" ]]; then
  disown "$VAULT_PID" "$WEB_PID" 2>/dev/null || true
  exit 0
fi

cleanup() {
  for pid in "$VAULT_PID" "$WEB_PID"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT INT TERM
wait
