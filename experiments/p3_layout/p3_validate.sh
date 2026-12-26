#!/usr/bin/env bash
# Run inside an unmodified copy of the kit in a local Linux environment.
set -euo pipefail
cd -- "$(dirname -- "$0")"
export PYTHONUTF8=1 PYTHONFAULTHANDLER=1
sha256sum -c SHA256SUMS
bash -n p3.sh
bash -n activate-h20.sh
python -V
python -m venv .local-check
py=.local-check/bin/python
"$py" -m pip install --disable-pip-version-check --no-index --find-links wheels -r requirements.txt
"$py" -m pip check
"$py" p3.py plan
"$py" -m unittest -v
"$py" rehearse.py evidence/queue
"$py" -u p3_rehearse.py evidence/full
"$py" -u p3_rehearse.py evidence/quota --quota
echo 'P3 LOCAL PASS (simulation only)'
