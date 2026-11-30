#!/usr/bin/env bash
# Record a test at a named spot and add it to the survey CSV.
#
# The dashboard must be running: it takes the measurements, and this marks the
# time window, waits, then saves a summary of what was measured in it.
#
# Usage:  bash scripts/survey.sh "Pump room" [seconds]
set -euo pipefail

if [[ $# -lt 1 || -z "$1" ]]; then
    echo "usage: bash scripts/survey.sh \"Location name\" [seconds]" >&2
    exit 2
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

PYTHON="$PROJECT_DIR/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"

ARGS=(--survey "$1")
[[ $# -ge 2 ]] && ARGS+=(--duration "$2")
exec "$PYTHON" -m netmon "${ARGS[@]}"
