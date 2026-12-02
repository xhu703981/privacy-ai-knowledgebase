#!/usr/bin/env bash
# Four-service live check: workbench, kb-vault, blind router, and Chutes.
# From the repo root on WSL:
#   export CHUTES_KEY_DIR=/home/xhu70/chutes-key
#   ./scripts/verify-full-e2e-chutes.sh
# The key file is mounted read-only into 8641 and is never printed.
# The workbench keeps the vault session in memory and sends Authorization: Bearer.
# This script does not read or print that token.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p evidence/live
SECONDS=0
EXIT_STATUS=1
printed_exit=0
print_exit() {
  set +e
  set +u
  trap '' PIPE
  if [[ "${printed_exit}" == "1" ]]; then
    return 0
  fi
  printed_exit=1
  local line
  line="$(printf 'elapsed_s=%s\nEXIT_CODE=%s' "${SECONDS}" "${EXIT_STATUS}")"
  printf '%s\n' "${line}" || printf '%s\n' "${line}" >&2
  mkdir -p evidence/live >/dev/null 2>&1
  printf '%s\n' "${line}" > evidence/live/exit.txt
  return 0
}
on_pipe() {
  EXIT_STATUS=1
  print_exit
  exit 141
}
cleanup_and_exit() {
  set +e
  set +u
  if [[ -n "${FIXTURE_DIR:-}" ]]; then
    rm -rf "$FIXTURE_DIR"
  fi
  print_exit
}
trap cleanup_and_exit EXIT
trap 'EXIT_STATUS=1; exit 130' INT
trap 'EXIT_STATUS=1; exit 143' TERM
trap 'EXIT_STATUS=1; exit 129' HUP
trap on_pipe PIPE

CANARY="${CHUTES_LIVE_CANARY:-CANARY-LIVE-E2E-5521}"
CLAUSE="The vendor's indemnification ceiling for direct damages is capped at \$250,000 per incident (Clause 9.2)."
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
  exit 1
fi
echo "PASS router-has-no-chutes-key"

vault_names="$(compose exec -T kb-vault printenv | awk -F= '/^(CHUTES_|LLM_API_KEY|OPENAI_API_KEY)=/ {print $1}')"
if [[ -n "${vault_names}" ]]; then
  echo "FAIL vault-has-no-model-key"
  exit 1
fi
echo "PASS vault-has-no-model-key"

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

PY="${ROOT}/kb-vault/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  python3 -m venv "$ROOT/kb-vault/.venv"
  "$PY" -m pip install -r "$ROOT/kb-vault/requirements.txt"
fi
FIXTURE_DIR="$(mktemp -d)"
CHUTES_LIVE_CANARY="$CANARY" CLAUSE_TEXT="$CLAUSE" FIXTURE_DIR="$FIXTURE_DIR" "$PY" - <<'PY'
import os
from pathlib import Path
import fitz
from openpyxl import Workbook

root = Path(os.environ["FIXTURE_DIR"])
canary = os.environ["CHUTES_LIVE_CANARY"]
clause = os.environ["CLAUSE_TEXT"]
pdf = fitz.open()
page = pdf.new_page()
page.insert_text((72, 72), clause)
pdf.save(root / "exposure.pdf")
pdf.close()
book = Workbook()
sheet = book.active
sheet.title = "Live_Codes"
sheet.append(["Account", "Code"])
sheet.append(["Reference", canary])
book.save(root / "live-codes.xlsx")
PY

set +e
PY_DEV="$ROOT/.venv/bin/python"
if [[ ! -x "$PY_DEV" ]]; then
  PY_DEV=python3
fi
E2E_PDF="$FIXTURE_DIR/exposure.pdf" E2E_XLSX="$FIXTURE_DIR/live-codes.xlsx" CHUTES_LIVE_CANARY="$CANARY" "$PY_DEV" scripts/verify_full_e2e_chutes.py
ui=$?
set -e

scan_logs() {
  local label="$1"
  local haystack="$2"
  local marker
  local count
  local bad=0
  for marker in "$CANARY" "indemnification" "250,000" "Clause 9.2"; do
    count="$(printf '%s' "$haystack" | grep -c -F "$marker" || true)"
    if [[ "$count" != "0" ]]; then
      echo "FAIL ${label} marker-count=${count}"
      bad=1
    fi
  done
  if [[ "$bad" == "0" ]]; then
    echo "PASS ${label} count=0"
  else
    ui=1
  fi
}

router_log="$(compose logs --no-color --tail 800 blind-router 2>&1 || true)"
scan_logs "router-log" "$router_log"

tee_log="$(compose logs --no-color --tail 800 tee-enclave-mock 2>&1 || true)"
ids="$(printf '%s\n' "$tee_log" | sed -n 's/.*accepted-instance \([0-9a-fA-F-]\{36\}\).*/\1/p' | sort -u)"
if [[ -n "$ids" ]]; then
  while IFS= read -r id; do
    echo "accepted-instance ${id}"
  done <<< "$ids"
else
  echo "accepted-instance none"
fi
printf '%s\n' "$tee_log" | grep -F 'verify-timing' || true

# The ledger file is created on the first anchor write. A missing file before any chat is not an anchor failure.
ledger_bytes="$(compose exec -T blind-router sh -c 'if [ -f /data/anchor-ledger.json ]; then wc -c < /data/anchor-ledger.json; else echo MISSING; fi' || echo MISSING)"
ledger_bytes="$(printf '%s' "$ledger_bytes" | tr -d '[:space:]')"
if [[ "$ledger_bytes" == "MISSING" || -z "$ledger_bytes" ]]; then
  if [[ "$ui" == "0" ]]; then
    echo "FAIL anchor-ledger-present reason=file-missing after the chat completed"
    ui=1
  else
    echo "NOTE anchor-ledger-present reason=file-missing chat-did-not-finish. The ledger is written on the first anchor, not at process start."
  fi
elif [[ "$ledger_bytes" == "0" ]]; then
  echo "FAIL anchor-ledger-present reason=empty"
  ui=1
else
  ledger="$(compose exec -T blind-router sh -c 'cat /data/anchor-ledger.json' || true)"
  scan_logs "anchor-ledger" "$ledger"
fi

vault_hits="$(compose exec -T -e "SCAN_CANARY=${CANARY}" kb-vault python - <<'PY'
import os
from pathlib import Path
markers = [os.environ["SCAN_CANARY"].encode(), b"indemnification", b"250,000", b"Clause 9.2"]
hits = 0
root = Path("/data/vault")
if not root.is_dir():
    print("missing")
    raise SystemExit
for path in root.rglob("*"):
    if not path.is_file():
        continue
    data = path.read_bytes()
    for marker in markers:
        if marker in data:
            hits += 1
print(hits)
PY
)"
if [[ "$vault_hits" == "0" ]]; then
  echo "PASS vault-plaintext count=0"
else
  echo "FAIL vault-plaintext count=${vault_hits}"
  ui=1
fi

EXIT_STATUS="$ui"
exit "$ui"
