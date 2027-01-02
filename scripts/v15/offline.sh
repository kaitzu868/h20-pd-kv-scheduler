#!/usr/bin/env bash
# Install only the standalone HTTP client, never change the engine environment.
set -euo pipefail
cd "$(dirname "$0")/../.."
sha256sum --check --quiet SHA256SUMS
if [[ "${1:-}" == "--check-host" ]]; then
    source scripts/activate-h20.sh
fi
python3 -m venv .client
.client/bin/python -m pip install --no-index --find-links wheels -r requirements.txt
.client/bin/python -m pip check
export H20_CLIENT="$PWD/.client/bin/python"
python3 scripts/v15/test_local.py -v
python3 scripts/v15/lab.py demo offline
if [[ "${1:-}" == "--check-host" ]]; then
    python scripts/v15/lab.py check
fi
