#!/usr/bin/env bash
# No machine power action, no automatic boot service.
set -eo pipefail
cd -- "$(dirname -- "$0")"
action=${1:-plan}
run=${2:-p2}
if [[ -x /root/h20-env/bin/python ]]; then
    cli=/root/h20-env/bin/python
else
    cli=python3
fi
case "$action" in
  plan) exec "$cli" pair_prep.py plan ;;
  archive) exec "$cli" pair_prep.py archive --run "$run" ;;
  status|stop) exec "$cli" manage.py "$action" "$run" ;;
  prepare|start|resume) ;;
  *) echo "Usage: bash pair.sh plan|prepare|start|status|stop|resume|archive [run_id]" >&2; exit 2 ;;
esac
source ./activate-h20.sh
python pair_prep.py plan
if [[ ! -x .client/bin/python ]]; then
    python -m venv .client
fi
.client/bin/python -m pip install --disable-pip-version-check --no-index --find-links wheels -r requirements.txt
.client/bin/python -m pip check
.client/bin/python -c 'import httpx, replay, pair_probe'
if [[ "$action" == prepare ]]; then
    exec python pair_prep.py prepare
fi
limits=(--limit-sec 1200 --idle-sec 360)
if [[ "$action" == resume ]]; then
    exec python manage.py resume "$run" "${limits[@]}"
fi
exec python manage.py start "$run" paircheck --reference "$PWD/reference" --model "$MODEL" \
    --seqs 64 --batch 4096 "${limits[@]}"
