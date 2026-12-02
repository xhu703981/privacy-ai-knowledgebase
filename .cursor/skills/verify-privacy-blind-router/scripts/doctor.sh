#!/usr/bin/env bash
# Read-only check that the workbench this run started is the one to drive.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
cd "$ROOT"

if [[ ! -f .run/instance.env ]]; then
  echo "doctor: missing .run/instance.env. Launch with ./start.sh --detach first." >&2
  exit 1
fi

# shellcheck disable=SC1091
source .run/instance.env

for name in VAULT_PID TEE_PID ROUTER_PID FRONTEND_PID VAULT_PORT TEE_PORT ROUTER_PORT FRONTEND_PORT; do
  if [[ -z "${!name:-}" ]]; then
    echo "doctor: $name is empty in .run/instance.env" >&2
    exit 1
  fi
done

if [[ "$VAULT_PORT" != "8642" || "$TEE_PORT" != "8641" || "$ROUTER_PORT" != "8640" || "$FRONTEND_PORT" != "4317" ]]; then
  echo "doctor: ports are ${VAULT_PORT}/${TEE_PORT}/${ROUTER_PORT}/${FRONTEND_PORT}, expected 8642/8641/8640/4317." >&2
  exit 1
fi

for pid in "$VAULT_PID" "$TEE_PID" "$ROUTER_PID" "$FRONTEND_PID"; do
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "doctor: recorded pid $pid is not running." >&2
    exit 1
  fi
done

if [[ ! -f trust/pinned-public.json ]]; then
  echo "doctor: trust/pinned-public.json is missing." >&2
  exit 1
fi

router_health="$(curl -sf "http://127.0.0.1:${ROUTER_PORT}/health")"
tee_health="$(curl -sf "http://127.0.0.1:${TEE_PORT}/health")"
vault_health="$(curl -sf "http://127.0.0.1:${VAULT_PORT}/health")"
web_html="$(curl -sf "http://127.0.0.1:${FRONTEND_PORT}/")"

python3 -c '
import json, sys
router = json.loads(sys.argv[1])
tee = json.loads(sys.argv[2])
vault = json.loads(sys.argv[3])
html = sys.argv[4]
if router.get("service") != "blind-router" or router.get("holdsPrivateKey") is not False or router.get("plaintextLogged") is not False:
    print("doctor: router health is not a blind courier", json.dumps(router), file=sys.stderr)
    raise SystemExit(1)
if tee.get("service") != "tee-enclave-mock" or tee.get("holdsPrivateKey") is not True:
    print("doctor: enclave health is unexpected", json.dumps(tee), file=sys.stderr)
    raise SystemExit(1)
if vault.get("service") != "kb-vault":
    print("doctor: vault health is unexpected", json.dumps(vault), file=sys.stderr)
    raise SystemExit(1)
if "Privacy AI Blind Router" not in html:
    print("doctor: workbench HTML does not contain Privacy AI Blind Router", file=sys.stderr)
    raise SystemExit(1)
' "$router_health" "$tee_health" "$vault_health" "$web_html"

if ! grep -q "Startup check passed: this process has no enclave private key" .run/router.log; then
  echo "doctor: router log is missing the no-private-key startup line." >&2
  exit 1
fi

echo "doctor: ok workbench=http://127.0.0.1:${FRONTEND_PORT} router-pid=${ROUTER_PID} usage=${USAGE_FILE:-data/usage.json}"
