#!/usr/bin/env bash
# AB1 (EVAL_CRITERIA_P0.md): one set per (policy, stray retention), each on fresh OSDs.
#   ab1-batch.sh [--out DIR] [--max N] [--straddling N] [--wipes N] SET...
#   SET = <policy>-stray<on|off>, e.g. both-strayoff replica-strayoff
# Per set: redeploy-osds.sh with profile ab1-SET; policy-ab1.conf (48 h windows) on the OSD
# hosts; ab1.py setup, calibrate, trials kill-replica, trials kill-primary, special, scan,
# judge, fsck; then (stray off only) N permanent-loss runs (ab1.py wipe). Sets already judged
# (judge-final.json) skip to their wipes; sets marked done are skipped; a failed step stops the batch (the set's files stay).
# Run on node0 as the eval user (it sudoes ab1.py). Log: $OUT/batch.log.
set -uo pipefail
R=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$R/results/eval/ab1; MAX=100; STRAD=20; WIPES=5
while [[ $# -gt 0 ]]; do case $1 in
  --out) OUT=$2; shift 2;; --max) MAX=$2; shift 2;; --straddling) STRAD=$2; shift 2;;
  --wipes) WIPES=$2; shift 2;; *) break;; esac; done
mkdir -p "$OUT"
. /usr/local/lib/rv-env
. "$R/scripts/eval/deploy/env.sh"
L=$OUT/batch.log
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$L"; }
ab1() { sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH \
          python3 "$R/scripts/eval/ab1.py" "$@"; }
FSID=$(expected_fsid)
[[ $(ceph fsid) == "$FSID" ]] || { say "FAIL not the primary cluster"; exit 1; }
for set in "$@"; do
  d=$OUT/$set
  [[ -f $d/done ]] && { say "skip $set (done)"; continue; }
  mkdir -p "$d"
  say "start $set"
  run() { say "  $set: $*"; "$@" >> "$d/run.log" 2>&1 || { say "FAIL $set: $* (see $d/run.log)"; exit 1; }; }
  if [[ ! -f $d/setup.json ]]; then
    run bash "$R/scripts/eval/deploy/redeploy-osds.sh" --fsid "$FSID" --profile "ab1-$set"
    for h in "${OSD_HOSTS[@]}"; do
      run scp -q "$R/scripts/eval/deploy/policy-ab1.conf" root@"$h":/etc/ceph/replicavault-policy.conf
      run on "$h" "chown root:root /etc/ceph/replicavault-policy.conf; chmod 0644 /etc/ceph/replicavault-policy.conf"
    done
    sleep 40   # the OSDs re-read the policy every 30 s
    run ab1 setup --dir "$d"
  fi
  if [[ ! -f $d/judge-final.json ]]; then   # once judged, the final scan is never redone
    [[ -f $d/calibration.json ]] || run ab1 calibrate --dir "$d"
    run ab1 trials --dir "$d" --seq kill-replica --max "$MAX" --straddling "$STRAD"
    run ab1 trials --dir "$d" --seq kill-primary --max "$MAX" --straddling "$STRAD"
    [[ -f $d/special.jsonl ]] || run ab1 special --dir "$d"
    run ab1 scan --dir "$d" --tag final
    run ab1 judge --dir "$d" --tag final
    run ab1 fsck --dir "$d" --tag final   # criterion 3, before the wipes recreate OSDs
    say "judged $set: $(tail -1 "$d/run.log" | cut -c1-600)"
  fi
  if [[ $set == *-strayoff ]]; then
    for k in $(seq 1 "$WIPES"); do
      grep -q "\"run\": $k," "$d/wipe.jsonl" 2>/dev/null && continue
      run ab1 wipe --dir "$d" --run "$k"
      say "  wipe $k: $(grep '"victim"' "$d/run.log" | tail -1 | cut -c1-300)"
    done
  fi
  touch "$d/done"; say "done $set"
done
say "batch finished"
