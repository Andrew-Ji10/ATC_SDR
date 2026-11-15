#!/usr/bin/env bash
# Board watch: the radio board's health over time, without streaming samples
# (radio/board_watch.py): pings, both ends of the cable, the board's uptime,
# temperatures, memory, iiod, iqstream's state and its kernel log.
#
#     pi/board_watch.sh                    # 1 hour, nothing else running: is the board stable idle?
#     pi/board_watch.sh 8h
#     pi/board_watch.sh 0 --streaming      # until Ctrl-C, next to atc_listen / rate_soak (another tmux window)
#
# The board's address comes from pi/pluto.conf. Output: recordings/boardwatch_<UTC time>/.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
need_venv

DURATION=1h
if [ $# -gt 0 ] && [ "${1#-}" = "$1" ]; then
    DURATION="$1"
    shift
fi
HOST=()
if [ -n "$PLUTO" ]; then
    H="${PLUTO#*:}"
    HOST=(--host "${H%%\?*}")
fi

cd "$ROOT"
exec "$PY" -u radio/board_watch.py --duration "$DURATION" "${HOST[@]}" "$@"
