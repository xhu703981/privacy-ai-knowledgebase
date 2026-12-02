#!/usr/bin/env bash
# Reset the local vault and run the empirical kb-vault checks against ./start.sh.
# The end-to-end answer comes from the mock enclave unless a Chutes key is configured.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${ROOT}/kb-vault/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  python3 -m venv "$ROOT/kb-vault/.venv"
  "$PY" -m pip install -r "$ROOT/kb-vault/requirements.txt"
elif ! "$PY" -c "import fastembed, numpy" >/dev/null 2>&1; then
  "$PY" -m pip install -r "$ROOT/kb-vault/requirements.txt"
fi

if [[ -z "$(find "$ROOT/kb-vault/models" -name '*.onnx' -print -quit 2>/dev/null)" ]]; then
  echo "Downloading BAAI/bge-small-en-v1.5 into kb-vault/models before the vault starts"
  HF_HUB_OFFLINE=0 HF_HUB_DISABLE_TELEMETRY=1 "$PY" -c "from fastembed import TextEmbedding; TextEmbedding(model_name='BAAI/bge-small-en-v1.5', cache_dir='kb-vault/models')"
fi

if [[ "${VERIFY_NO_RESTART:-}" != "1" ]]; then
  ./scripts/stop.sh || true
  rm -rf data/vault data/anchor-ledger.json
  mkdir -p data
  ./start.sh --detach
fi

set +e
"$PY" "$ROOT/scripts/verify-kb-vault.py"
py_status=$?
PY_DEV="$ROOT/.venv/bin/python"
if [[ ! -x "$PY_DEV" ]]; then
  PY_DEV=python3
fi
"$PY_DEV" "$ROOT/scripts/verify_kb_vault_e2e.py"
e2e_status=$?
set -e

if [[ "$py_status" != "0" || "$e2e_status" != "0" ]]; then
  echo "FAIL verify-kb-vault py=${py_status} e2e=${e2e_status}"
  exit 1
fi
echo "PASS verify-kb-vault"
