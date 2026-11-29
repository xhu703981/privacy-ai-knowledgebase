#!/usr/bin/env bash
# 只结束 .run/instance.env 或 .run/*.pid 里记录的进程，不按进程名清理。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

pids=()
if [[ -f .run/instance.env ]]; then
  # shellcheck disable=SC1091
  source .run/instance.env
  for pid in "${TEE_PID:-}" "${ROUTER_PID:-}" "${FRONTEND_PID:-}"; do
    if [[ -n "$pid" ]]; then
      pids+=("$pid")
    fi
  done
fi

if [[ ${#pids[@]} -eq 0 ]]; then
  for file in .run/tee.pid .run/router.pid .run/frontend.pid; do
    if [[ -f "$file" ]]; then
      pids+=("$(cat "$file")")
    fi
  done
fi

if [[ ${#pids[@]} -eq 0 ]]; then
  echo "没有记录中的演示进程。"
  exit 0
fi

for pid in "${pids[@]}"; do
  if kill -0 "$pid" 2>/dev/null; then
    kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    echo "已结束 $pid"
  fi
done

rm -f .run/tee.pid .run/router.pid .run/frontend.pid .run/instance.env
