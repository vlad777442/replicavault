#!/usr/bin/env bash
# S6 in one command, on node0 as the usual user (sudo, ssh root@nodeN):   sim/s6/run-s6.sh [DIR]
# DIR defaults to results/eval/s6/<UTC time>. About 4.5 h: run it in tmux. After a failed step, the same
# command with the same DIR goes on where it stopped (not inside the replay; see run_s6.py).
set -euo pipefail
H=$(dirname "$(readlink -f "$0")")
D=${1:-$H/../../results/eval/s6/$(date -u +%Y%m%dT%H%M%SZ)}
mkdir -p "$D"
. /usr/local/lib/rv-env
sudo -E env PATH="$PATH" PYTHONPATH="${PYTHONPATH:-}" LD_LIBRARY_PATH="$LD_LIBRARY_PATH" PYTHONDONTWRITEBYTECODE=1 \
  python3 "$H/run_s6.py" all "$D" 2>&1 | tee -a "$D/run.log"
