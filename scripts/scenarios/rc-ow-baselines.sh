#!/usr/bin/env bash
# The r-scenarios' ow baselines (CLAUDE.md ground rule 9), one after another. Each is
# independent: a failure is recorded and the next one starts. Waits first for any
# r-scenario still running. Logs: /data/rc-<name>-ow.log; summary: /data/rc-ow-baselines.txt
#
#   rc-ow-baselines.sh [name ...]      (default: r09 r04 r05 r07 r10 r08 r06)
cd "$(dirname "$0")/../.." || exit 1
S=scripts/scenarios
export RV_DEEP_FSCK_BATCH=0
declare -A CMD=(
  [r04]="$S/r04-policy.sh"
  [r05]="$S/r05-freeze.sh"
  [r06]="env R06_FSCK=quick R06_TRIGGER_TIMEOUT=120 $S/r06-crash-release.sh --runs 2"
  [r07]="$S/r07-full.sh"
  [r08]="env R08_T1=1500 $S/r08-stray.sh"
  [r09]="$S/r09-counters.sh"
  [r10]="$S/r10-load.sh"
)
names=("$@"); (( ${#names[@]} )) || names=(r09 r04 r05 r07 r10 r08 r06)
while pgrep -f 'scenarios/r[0-9][0-9]-' >/dev/null; do sleep 30; done
for n in "${names[@]}"; do
  echo "$(date +%FT%T) start $n: ${CMD[$n]}" >> /data/rc-ow-baselines.txt
  ${CMD[$n]} > "/data/rc-$n-ow.log" 2>&1; rc=$?
  # a scenario that died may leave r04's bad policy directory behind
  sudo -n chown root:root /etc/replicavault 2>/dev/null; sudo -n chmod 0755 /etc/replicavault 2>/dev/null
  echo "$(date +%FT%T) end $n: exit $rc ($(grep -E '\[ow\]:' "/data/rc-$n-ow.log" | tail -1))" >> /data/rc-ow-baselines.txt
done
