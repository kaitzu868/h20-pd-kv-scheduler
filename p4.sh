#!/usr/bin/env bash
set -eo pipefail
cd -- "$(dirname -- "$0")"
action=${1:-plan}
shift || true
cli=python3
if [[ -x /root/h20-env/bin/python ]]; then cli=/root/h20-env/bin/python; fi
case "$action" in
    plan) exec "$cli" p4.py ;;
    prepare|status|stop|disarm|archive) exec bash p3.sh "$action" "$@" ;;
    verify) exec "$cli" p4.py "runs/${1:?run ID required}" ;;
    start|resume) ;;
    *) echo "plan | prepare | start ID | status ID | stop ID | disarm ID | resume ID SECONDS | verify ID | archive ID" >&2; exit 2 ;;
esac
id=${1:?run ID required}
shift
limit=2400
if [[ "$action" == resume ]]; then
    limit=${1:?seconds remaining required}
    shift
    [[ "$limit" =~ ^[1-9][0-9]{0,3}$ ]] && ((limit<=2400)) || exit 2
fi
if (( $# )) && [[ $# != 2 || "$1" != --poweroff-host || -z "$2" ]]; then exit 2; fi
source ./activate-h20.sh
if [[ ! -x .client/bin/python ]]; then bash p3.sh prepare; fi
opts=(--limit-sec "$limit" --idle-sec 420 --grace-sec 90)
if [[ "$action" == start ]]; then
    exec python manage.py start "$id" p4 --model "$MODEL" "${opts[@]}" "$@"
else
    exec python manage.py resume "$id" "${opts[@]}" "$@"
fi
