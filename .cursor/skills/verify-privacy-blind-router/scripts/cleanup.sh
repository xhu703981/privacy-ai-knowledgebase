#!/usr/bin/env bash
# Stop only the instance this skill launched. Evidence directories stay.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
cd "$ROOT"

"$ROOT/scripts/stop.sh"

echo "cleanup: recorded processes stopped. Evidence kept at .cursor/skills/verify-privacy-blind-router/evidence/"
