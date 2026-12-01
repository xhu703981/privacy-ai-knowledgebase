#!/usr/bin/env bash
# Stop only the PIDs recorded in .run/instance.env or .run/*.pid. Never match by process name.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

pids=()
if [[ -f .run/instance.env ]]; then
  # shellcheck disable=SC1091
  source .run/instance.env
  for pid in "${VAULT_PID:-}" "${TEE_PID:-}" "${ROUTER_PID:-}" "${FRONTEND_PID:-}"; do
    if [[ -n "$pid" ]]; then
      pids+=("$pid")
    fi
  done
fi

if [[ ${#pids[@]} -eq 0 ]]; then
  for file in .run/vault.pid .run/tee.pid .run/router.pid .run/frontend.pid; do
    if [[ -f "$file" ]]; then
      pids+=("$(cat "$file")")
    fi
  done
fi

if [[ ${#pids[@]} -eq 0 ]]; then
  echo "No recorded demo processes."
  exit 0
fi

for pid in "${pids[@]}"; do
  if kill -0 "$pid" 2>/dev/null; then
    kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    echo "Stopped $pid"
  fi
done

rm -f .run/vault.pid .run/tee.pid .run/router.pid .run/frontend.pid .run/instance.env
