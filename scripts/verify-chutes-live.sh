#!/usr/bin/env bash
# One live Chutes check. The key file is mounted read-only into 8641 and is never printed.
# From the repo root on the workstation:
#   export CHUTES_KEY_DIR=/home/xhu70/chutes-key
#   ./scripts/verify-chutes-live.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CANARY="${CHUTES_LIVE_CANARY:-CANARY-LIVE-8841}"
export CHUTES_MODEL="${CHUTES_MODEL:-google/gemma-4-31B-turbo-TEE}"
export CHUTES_CHUTE_ID="${CHUTES_CHUTE_ID:-42ee92ba-a537-5a73-8741-876067750db7}"
unset CHUTES_API_KEY CHUTES_KEY CHUTES_API_TOKEN || true

if [[ -z "${CHUTES_KEY_DIR:-}" || ! -f "${CHUTES_KEY_DIR}/api-key" || ! -s "${CHUTES_KEY_DIR}/api-key" ]]; then
  echo "FAIL key-present"
  echo "Set CHUTES_KEY_DIR to a directory that contains a non-empty api-key file. The file is read only inside 8641."
  exit 1
fi
CHUTES_KEY_DIR="$(cd "${CHUTES_KEY_DIR}" && pwd)"
export CHUTES_KEY_DIR
echo "PASS key-present"

if docker info >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif sudo docker info >/dev/null 2>&1; then
  COMPOSE=(sudo docker compose)
else
  echo "FAIL docker"
  exit 1
fi

compose() {
  "${COMPOSE[@]}" -f docker-compose.yml -f docker-compose.chutes.yml "$@"
}

compose up -d --build --wait

names="$(compose exec -T blind-router printenv | awk -F= '/^(CHUTES_|LLM_API_KEY|OPENAI_API_KEY|TEE_KEY_SEED|TEE_PRIVATE_KEY)=/ {print $1}')"
cpk="$(compose exec -T blind-router printenv | grep -c 'cpk_' || true)"
if [[ -n "${names}" || "${cpk}" != "0" ]]; then
  echo "FAIL router-has-no-chutes-key"
  printf '%s\n' "$names"
  exit 1
fi
echo "PASS router-has-no-chutes-key"

if compose exec -T tee-enclave-mock sh -c 'test -r /run/chutes-key/api-key && test -z "${CHUTES_API_KEY:-}"'; then
  echo "PASS key-visible-to-8641"
else
  echo "FAIL key-visible-to-8641"
  exit 1
fi
if compose exec -T tee-enclave-mock sh -c 'touch /run/chutes-key/.write-probe' >/dev/null 2>&1; then
  echo "FAIL key-mount-read-only"
  exit 1
fi
echo "PASS key-mount-read-only"

set +e
PY_DEV="$ROOT/.venv/bin/python"
if [[ ! -x "$PY_DEV" ]]; then
  PY_DEV=python3
fi
CHUTES_LIVE_CANARY="$CANARY" "$PY_DEV" scripts/verify_chutes_live.py
ui=$?
set -e

router_log="$(compose logs --no-color --tail 800 blind-router 2>&1 || true)"
router_count="$(printf '%s' "$router_log" | grep -c -F "$CANARY" || true)"
if [[ "$router_count" == "0" ]]; then
  echo "PASS router-log-canary count=0"
else
  echo "FAIL router-log-canary count=${router_count}"
  ui=1
fi

ledger="$(compose exec -T blind-router sh -c 'cat /data/anchor-ledger.json 2>/dev/null' || true)"
if [[ -z "$ledger" ]]; then
  echo "FAIL anchor-ledger-present"
  ui=1
else
  ledger_count="$(printf '%s' "$ledger" | grep -c -F "$CANARY" || true)"
  if [[ "$ledger_count" == "0" ]]; then
    echo "PASS anchor-ledger-canary count=0"
  else
    echo "FAIL anchor-ledger-canary count=${ledger_count}"
    ui=1
  fi
fi

exit "$ui"
