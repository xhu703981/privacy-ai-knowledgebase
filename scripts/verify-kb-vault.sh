#!/usr/bin/env bash
# Reset the local vault and run the empirical kb-vault checks against ./start.sh.
# The end-to-end answer comes from the mock enclave unless a Chutes key is configured.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "${VERIFY_NO_RESTART:-}" != "1" ]]; then
  ./scripts/stop.sh || true
  rm -rf data/vault data/anchor-ledger.json
  mkdir -p data
  ./start.sh --detach
fi

PY="${ROOT}/kb-vault/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "FAIL kb-vault virtualenv is missing. Run ./start.sh once so it can be created." >&2
  exit 1
fi

set +e
"$PY" "$ROOT/scripts/verify-kb-vault.py"
py_status=$?
node "$ROOT/scripts/verify-kb-vault-e2e.mjs"
node_status=$?
set -e

if [[ "$py_status" != "0" || "$node_status" != "0" ]]; then
  echo "FAIL verify-kb-vault py=${py_status} e2e=${node_status}"
  exit 1
fi
echo "PASS verify-kb-vault"
