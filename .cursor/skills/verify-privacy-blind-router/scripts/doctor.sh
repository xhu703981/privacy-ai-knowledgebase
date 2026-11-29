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

for name in TEE_PID ROUTER_PID FRONTEND_PID TEE_PORT ROUTER_PORT FRONTEND_PORT; do
  if [[ -z "${!name:-}" ]]; then
    echo "doctor: $name is empty in .run/instance.env" >&2
    exit 1
  fi
done

if [[ "$TEE_PORT" != "8641" || "$ROUTER_PORT" != "8640" || "$FRONTEND_PORT" != "4317" ]]; then
  echo "doctor: ports are ${TEE_PORT}/${ROUTER_PORT}/${FRONTEND_PORT}, expected 8641/8640/4317." >&2
  exit 1
fi

for pid in "$TEE_PID" "$ROUTER_PID" "$FRONTEND_PID"; do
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
web_html="$(curl -sf "http://127.0.0.1:${FRONTEND_PORT}/")"

node -e '
const router = JSON.parse(process.argv[1]);
const tee = JSON.parse(process.argv[2]);
const html = process.argv[3];
if (router.service !== "blind-router" || router.holdsPrivateKey !== false || router.plaintextLogged !== false) {
  console.error("doctor: router health is not a blind courier", router);
  process.exit(1);
}
if (tee.service !== "tee-enclave-mock" || tee.holdsPrivateKey !== true) {
  console.error("doctor: enclave health is unexpected", tee);
  process.exit(1);
}
if (!html.includes("盲路由工作台")) {
  console.error("doctor: workbench HTML does not contain 盲路由工作台");
  process.exit(1);
}
' "$router_health" "$tee_health" "$web_html"

if ! grep -q "启动自检通过：本进程没有飞地私钥" .run/router.log; then
  echo "doctor: router log is missing the no-private-key startup line." >&2
  exit 1
fi

echo "doctor: ok workbench=http://127.0.0.1:${FRONTEND_PORT} router-pid=${ROUTER_PID} usage=${USAGE_FILE:-data/usage.json}"
