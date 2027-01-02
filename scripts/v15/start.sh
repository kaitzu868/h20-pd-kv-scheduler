#!/usr/bin/env bash
# No power actions. Only this explicitly requested job runs in a new session.
set -euo pipefail
cd "$(dirname "$0")/../.."
source scripts/activate-h20.sh
sha256sum --check --quiet SHA256SUMS
export H20_CLIENT="$PWD/.client/bin/python"
[[ -x "$H20_CLIENT" && -s out/v15/verified.json ]] || { echo "Complete offline checks first"; exit 1; }
[[ "$1" =~ ^[A-Za-z][A-Za-z0-9_-]{0,47}$ ]] || exit 2
log="out/v15/$1-$(date -u +%Y%m%d-%H%M%S).log"
nohup setsid python -u scripts/v15/lab.py run "$@" </dev/null >"$log" 2>&1 &
echo "pid=$! log=$log"
