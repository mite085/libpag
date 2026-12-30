#!/usr/bin/env bash
# run.sh — thin wrapper around roundtrip.py. Forwards every argument verbatim.
#
# Examples:
#   ./run.sh --concurrency 4
#   ./run.sh solid-card res-anim-short-ease
#   ./run.sh --only text --no-render
set -u
set -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/roundtrip.py" "$@"
