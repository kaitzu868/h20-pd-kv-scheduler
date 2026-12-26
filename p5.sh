#!/usr/bin/env bash
set -eo pipefail
cd -- "$(dirname -- "$0")"
action=${1:-plan}
shift || true
cli=python3
quota=()
export P5_PROFILE=0
if [[ -x /root/h20-env/bin/python ]]; then cli=/root/h20-env/bin/python; fi
case "$action" in
    plan) exec "$cli" p5.py ;;
    prepare) bash p3.sh prepare; exec "$cli" p5_profile.py check ;;
    status|stop|disarm|archive) exec bash p3.sh "$action" "$@" ;;
    verify) exec "$cli" p5.py "runs/${1:?run ID required}" ;;
    start-profile) export P5_PROFILE=1; action=start ;;
    start-8) action=start; quota=(--kv-gib 8) ;;
    start|resume) ;;
    *) echo "plan | prepare | start ID | start-profile ID | start-8 ID | status ID | stop ID | disarm ID | resume ID SECONDS | verify ID | archive ID" >&2; exit 2 ;;
esac
id=${1:?run ID required}
shift
limit=4050
if [[ "$action" == resume ]]; then
    limit=${1:?seconds remaining required}
    shift
    [[ "$limit" =~ ^[1-9][0-9]{0,3}$ ]] && ((limit<=4050)) || exit 2
fi
if (( $# )) && [[ $# != 2 || "$1" != --poweroff-host || -z "$2" ]]; then exit 2; fi
source ./activate-h20.sh
if [[ ! -x .client/bin/python ]]; then bash p3.sh prepare; fi
opts=(--limit-sec "$limit" --idle-sec 540 --grace-sec 90)
if [[ "$action" == start ]]; then
    exec python manage.py start "$id" p5 --model "$MODEL" "${quota[@]}" "${opts[@]}" "$@"
else
    exec python manage.py resume "$id" "${opts[@]}" "$@"
fi
