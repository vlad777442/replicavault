#!/usr/bin/env bash
# All P0 runs (EVAL_CRITERIA_P0.md: 6 cells x 3 runs), interleaved: run 1 of every cell, then
# run 2, then run 3. A run that fails (driver error, timing missed, infeasible plan) keeps its
# directory as <dir>.failed-<n> with its log and is retried, at most twice; every attempt is
# listed in results/eval/p0/batch.log. Run on node0 as the eval user (it sudoes p0.py).
#   p0-batch.sh [runs...]     default: 1 2 3
#   P0_CELLS="S-I1-Wpost S-I2-Wpost S-I1-Wpre" P0_OUT=results/eval/p0-wall p0-batch.sh
#                             the wall-epoch follow-up (rc-eval, profile rv-full-wallep)
set -uo pipefail
R=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$R/${P0_OUT:-results/eval/p0}
mkdir -p "$OUT"
. /usr/local/lib/rv-env
CELLS=${P0_CELLS:-"F-I1-Wout F-I2-Wout S-I1-Wout S-I2-Wout S-I1-Win S-I2-Win"}
for k in ${@:-1 2 3}; do
  for c in $CELLS; do
    d=$OUT/$c-r$k
    if [[ -f $d/run.json ]] && python3 -c "import json,sys; sys.exit(0 if 'verdict' in json.load(open('$d/run.json')) else 1)"; then
      continue
    fi
    for attempt in 1 2 3; do
      echo "$(date -u +%FT%TZ) start $c r$k attempt $attempt" >> $OUT/batch.log
      sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH \
        python3 $R/scripts/eval/p0.py run --cell $c --run $k --dir $d > $d.log 2>&1
      rc=$?
      if [[ $rc -eq 0 ]]; then
        echo "$(date -u +%FT%TZ) done  $c r$k: $(tail -1 $d.log | cut -c1-300)" >> $OUT/batch.log
        break
      fi
      echo "$(date -u +%FT%TZ) FAIL  $c r$k attempt $attempt rc=$rc: $(grep -E 'Error|infeasible|timing' $d.log | tail -1 | cut -c1-300)" >> $OUT/batch.log
      sudo mv $d $d.failed-$attempt; mv $d.log $d.failed-$attempt.log
      sudo systemctl stop p0-b1 2>/dev/null; sudo pkill -f "rv-epochs[.]py watch"
    done
  done
done
echo "$(date -u +%FT%TZ) batch finished" >> $OUT/batch.log
