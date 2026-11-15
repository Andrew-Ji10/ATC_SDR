#!/usr/bin/env bash
# Rate soak: stream the radio at several sample rates, 10 minutes each by default,
# and report which rates it holds and which make it stall, drop, overheat or hang
# (radio/rate_soak.py). On a hang it saves the board's state, reboots it and goes on.
#
#     pi/rate_soak.sh                                  # 5 10 15 18 20 21.6 MSPS, 10 min each (~1 h 3 min)
#     pi/rate_soak.sh --rates 18 20 21.6 --each 20m
#     pi/rate_soak.sh --pattern                        # test pattern: the board's CPU and network only
#
# Run it in tmux. The radio comes from pi/pluto.conf, through iqstream (packed:<address>).
# Output: recordings/ratesoak_<UTC time>/ (summary.txt, seconds.csv, events.csv).
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
need_venv

DEV=()
if [ -n "$PLUTO" ]; then
    DEV=(--device "packed:${PLUTO#*:}")
fi

cd "$ROOT"
exec "$PY" -u radio/rate_soak.py "${DEV[@]}" "$@"
