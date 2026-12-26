#!/usr/bin/env bash
# Isolated local Linux copy only. No GPU, cloud API, or power action.
set -euo pipefail
cd -- "$(dirname -- "$0")"
export PYTHONUTF8=1 PYTHONFAULTHANDLER=1
sha256sum -c SHA256SUMS
for f in p4.sh p5.sh p3.sh activate-h20.sh; do bash -n "$f"; done
python3 -V
mkdir -p .local-deps
for w in wheels/*.whl; do python3 -m zipfile -e "$w" .local-deps; done
export PYTHONPATH="$PWD/.local-deps"
bash p5.sh plan
python3 -m unittest -v
python3 -u p5_rehearse.py evidence/locality
echo 'P5 LOCAL PASS (mock only)'
