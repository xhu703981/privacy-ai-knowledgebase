#!/usr/bin/env bash
# One-command local start: vault, enclave, blind router, workbench.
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

export TEE_KEY_SEED="${TEE_KEY_SEED:-privacy-ai-blind-router-demo-v1}"
export DEMO_API_KEY="${DEMO_API_KEY:-sk-demo-blind-router}"
export TENANT_ID="${TENANT_ID:-demo-enterprise}"
export TENANT_NAME="${TENANT_NAME:-Acme}"
export TEE_PROVIDER="${TEE_PROVIDER:-mock}"
PORT_TEE="${TEE_PORT:-8641}"
PORT_ROUTER="${ROUTER_PORT:-8640}"
PORT_VAULT="${VAULT_PORT:-8642}"
PORT_WEB="${FRONTEND_PORT:-4317}"
export VAULT_DIR="${VAULT_DIR:-$ROOT/data/vault}"
export PIN_FILE="${PIN_FILE:-$ROOT/trust/pinned-public.json}"
export USAGE_FILE="${USAGE_FILE:-$ROOT/data/usage.json}"
export ANCHOR_LEDGER="${ANCHOR_LEDGER:-$ROOT/data/anchor-ledger.json}"
export CORS_ORIGIN="${CORS_ORIGIN:-*}"
export TEE_UPSTREAM="http://127.0.0.1:${PORT_TEE}"

mkdir -p .run data "$(dirname "$USAGE_FILE")" "$(dirname "$ANCHOR_LEDGER")"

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

if port_open "$PORT_TEE" || port_open "$PORT_ROUTER" || port_open "$PORT_VAULT" || port_open "$PORT_WEB"; then
  echo "Port ${PORT_TEE} / ${PORT_ROUTER} / ${PORT_VAULT} / ${PORT_WEB} is already in use. If this is a previous demo, run ./scripts/stop.sh" >&2
  exit 1
fi

install_if_needed() {
  local dir="$1"
  if [[ ! -d "$dir/node_modules" ]]; then
    echo "Installing dependencies: $dir"
    npm install --prefix "$dir"
  fi
}

ensure_venv() {
  local dir="$1"
  if [[ ! -x "$dir/.venv/bin/python" ]]; then
    echo "Installing the Python environment: $dir"
    python3 -m venv "$dir/.venv"
  fi
  if ! "$dir/.venv/bin/python" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
    echo "Installing pinned Python packages: $dir"
    "$dir/.venv/bin/pip" install -r "$dir/requirements.txt"
  fi
}

ensure_venv blind-router
ensure_venv tee-enclave-mock
install_if_needed frontend

if [[ ! -f "$PIN_FILE" || ! -f frontend/src/trust/pinned-trust.json ]]; then
  python3 scripts/derive_trust.py
fi

if [[ ! -x kb-vault/.venv/bin/python ]]; then
  echo "Installing the knowledge-base virtualenv"
  python3 -m venv kb-vault/.venv
  kb-vault/.venv/bin/pip install -r kb-vault/requirements.txt
elif ! kb-vault/.venv/bin/python -c "import fastembed, numpy" >/dev/null 2>&1; then
  echo "Installing local embedding packages into the knowledge-base virtualenv"
  kb-vault/.venv/bin/pip install -r kb-vault/requirements.txt
fi

: > .run/tee.log
: > .run/router.log
: > .run/vault.log
: > .run/frontend.log

# The vault never receives a model key. It refuses to boot if one is present.
setsid env \
  -u LLM_API_KEY \
  -u OPENAI_API_KEY \
  -u CHUTES_API_KEY \
  -u CHUTES_KEY \
  -u CHUTES_API_TOKEN \
  -u CHUTES_KEY_DIR \
  VAULT_DIR="$VAULT_DIR" \
  PORT="$PORT_VAULT" \
  ENABLE_LOCAL_EMBEDDINGS="${ENABLE_LOCAL_EMBEDDINGS:-true}" \
  RETRIEVAL_MIN_COSINE="${RETRIEVAL_MIN_COSINE:-0.50}" \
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

# The chain private key stays with the blind router. The enclave does not need it.
setsid env -u CHAIN_PRIVATE_KEY -u CHAIN_RPC_URL \
  PYTHONUNBUFFERED=1 \
  PYTHONPATH="$ROOT/tee-enclave-mock/src" \
  PORT="$PORT_TEE" \
  PIN_FILE="$PIN_FILE" \
  "$ROOT/tee-enclave-mock/.venv/bin/python" -m uvicorn tee_enclave.app:app --app-dir "$ROOT/tee-enclave-mock/src" --host 0.0.0.0 --port "$PORT_TEE" --log-level warning \
  >> .run/tee.log 2>&1 &
TEE_PID=$!
echo "$TEE_PID" > .run/tee.pid

# Strip the seed and every model key from the blind router environment. An extra key makes it refuse to start.
setsid env \
  -u TEE_KEY_SEED \
  -u TEE_PRIVATE_KEY \
  -u LLM_API_KEY \
  -u LLM_BASE_URL \
  -u LLM_MODEL \
  -u PHALA_API_KEY \
  -u PHALA_BASE_URL \
  -u PHALA_MODEL \
  -u NEAR_AI_API_KEY \
  -u NEAR_AI_BASE_URL \
  -u NEAR_AI_MODEL \
  -u NEAR_ATTESTATION_URL \
  -u ATTESTATION_URL \
  -u ATTESTATION_API_KEY \
  -u PHALA_ATTESTATION_URL \
  -u TEE_PROVIDER \
  -u MOCK_MODE \
  -u CHUTES_API_KEY \
  -u CHUTES_KEY \
  -u CHUTES_API_TOKEN \
  -u CHUTES_KEY_DIR \
  -u CHUTES_MODEL \
  -u CHUTES_CHUTE_ID \
  -u CHUTES_API_BASE \
  -u CHUTES_MODELS_BASE \
  PORT="$PORT_ROUTER" \
  TEE_UPSTREAM="$TEE_UPSTREAM" \
  DEMO_API_KEY="$DEMO_API_KEY" \
  TENANT_ID="$TENANT_ID" \
  TENANT_NAME="$TENANT_NAME" \
  USAGE_FILE="$USAGE_FILE" \
  ANCHOR_LEDGER="$ANCHOR_LEDGER" \
  CHAIN_RPC_URL="${CHAIN_RPC_URL:-}" \
  CHAIN_PRIVATE_KEY="${CHAIN_PRIVATE_KEY:-}" \
  CHAIN_NAME="${CHAIN_NAME:-base-sepolia}" \
  CORS_ORIGIN="$CORS_ORIGIN" \
  ROUTER_RATE_PER_SEC="${ROUTER_RATE_PER_SEC:-10}" \
  ROUTER_BURST="${ROUTER_BURST:-30}" \
  PYTHONUNBUFFERED=1 \
  PYTHONPATH="$ROOT/blind-router/src" \
  "$ROOT/blind-router/.venv/bin/python" -m uvicorn blind_router.main:app --app-dir "$ROOT/blind-router/src" --host 0.0.0.0 --port "$PORT_ROUTER" --log-level warning \
  >> .run/router.log 2>&1 &
ROUTER_PID=$!
echo "$ROUTER_PID" > .run/router.pid

setsid node frontend/node_modules/vite/bin/vite.js --config "$ROOT/frontend/vite.config.ts" --host 0.0.0.0 --port "$PORT_WEB" --strictPort >> .run/frontend.log 2>&1 &
WEB_PID=$!
echo "$WEB_PID" > .run/frontend.pid

cat > .run/instance.env <<EOF
TEE_PID=$TEE_PID
ROUTER_PID=$ROUTER_PID
FRONTEND_PID=$WEB_PID
VAULT_PID=$VAULT_PID
TEE_PORT=$PORT_TEE
ROUTER_PORT=$PORT_ROUTER
VAULT_PORT=$PORT_VAULT
FRONTEND_PORT=$PORT_WEB
VAULT_DIR=$VAULT_DIR
USAGE_FILE=$USAGE_FILE
ANCHOR_LEDGER=$ANCHOR_LEDGER
STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

ready=0
for _ in $(seq 1 80); do
  if curl -sf "http://127.0.0.1:${PORT_TEE}/health" >/dev/null \
    && curl -sf "http://127.0.0.1:${PORT_ROUTER}/health" >/dev/null \
    && curl -sf "http://127.0.0.1:${PORT_VAULT}/health" >/dev/null \
    && curl -sf "http://127.0.0.1:${PORT_WEB}/" >/dev/null; then
    ready=1
    break
  fi
  sleep 0.25
done

if [[ "$ready" != "1" ]]; then
  echo "Services were not ready in time. See .run/tee.log .run/router.log .run/vault.log .run/frontend.log" >&2
  for pid in "$VAULT_PID" "$TEE_PID" "$ROUTER_PID" "$WEB_PID"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    fi
  done
  exit 1
fi

echo "Workbench     http://127.0.0.1:${PORT_WEB}"
echo "Blind router  http://127.0.0.1:${PORT_ROUTER}"
echo "Knowledge vault http://127.0.0.1:${PORT_VAULT}"
echo "Enclave       http://127.0.0.1:${PORT_TEE}/v1/attestation"
echo "Router log    $ROOT/.run/router.log"

if [[ "$DETACH" == "1" ]]; then
  disown "$VAULT_PID" "$TEE_PID" "$ROUTER_PID" "$WEB_PID" 2>/dev/null || true
  exit 0
fi

cleanup() {
  for pid in "$VAULT_PID" "$TEE_PID" "$ROUTER_PID" "$WEB_PID"; do
    if kill -0 "$pid" 2>/dev/null; then
      kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT INT TERM
wait
