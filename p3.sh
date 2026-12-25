#!/usr/bin/env bash
# No cloud API calls. Shutdown requires --poweroff-host on this specific invocation.
set -eo pipefail
cd -- "$(dirname -- "$0")"
action=$1
shift || true
cli=python3
if [[ -x /root/h20-env/bin/python ]]; then cli=/root/h20-env/bin/python; fi
case "$action" in
    plan|verify|archive) exec "$cli" p3.py "$action" "$@" ;;
    status|stop|disarm) exec "$cli" manage.py "$action" "$@" ;;
    prepare|start|resume|quota) ;;
    *) echo "p3.sh plan | prepare | start ID | status ID | stop ID | disarm ID | resume ID | verify ID | archive ID | quota ID BASE WINNER [--multi ...]" >&2; exit 2 ;;
esac
source ./activate-h20.sh
if [[ ! -x .client/bin/python ]]; then python -m venv .client; fi
.client/bin/python -m pip install --disable-pip-version-check --no-index --find-links wheels -r requirements.txt
.client/bin/python -m pip check
.client/bin/python -c 'import replay, httpx, sampling'
if [[ "$action" == prepare ]]; then exec python p3.py prepare; fi
id=$1
shift
limits=(--limit-sec 17100 --idle-sec 420 --grace-sec 120)
if [[ "$action" == resume ]]; then
    if [[ $# -lt 1 || "$1" != "--limit-sec" ]]; then
        echo "resume needs --limit-sec SECONDS for the remaining budget" >&2; exit 2
    fi
    exec python manage.py resume "$id" "${limits[@]}" "$@"
fi
args=(--model "$MODEL" --batch 4096 --seqs 64 --c2)
if [[ "$action" == quota ]]; then
    if [[ $# -lt 2 ]]; then echo "quota requires BASE and WINNER from the normal run" >&2; exit 2; fi
    args+=(--base-rps "$1" --winner "$2" --kv-gib 16 --limit-sec 11700)
    shift 2
fi
exec python manage.py start "$id" p3 "${limits[@]}" "${args[@]}" "$@"
