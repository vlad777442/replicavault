#!/usr/bin/env bash
# The r-scenarios on the rc build (RC_CRITERIA.md gates), one after another, with the
# same settings as their ow baselines (rc-ow-baselines.sh) except where the criteria
# ask for more: r06 10 runs with a deep fsck per run, r10 two runs (A/B repeated).
# Each is independent: a failure is recorded and the next one starts. Only the last
# scenario runs the batch deep fsck (one batch). Logs: /data/rc-<name>-rc.log;
# summary: /data/rc-rc-runs.txt
#
#   rc-rc-runs.sh [name ...]      (default: r09 r01 r02 r05 r04 r07 r08 r10 r06)
cd "$(dirname "$0")/../.." || exit 1
S=scripts/scenarios
declare -A CMD=(
  [r01]="$S/r01-expiry.sh"
  [r02]="env R01_NAME=r02-asymmetric R01_STRICT_ROLES=1 $S/r01-expiry.sh"
  [r04]="$S/r04-policy.sh"
  [r03]="env R03_FAKED_BUILD=rc-libc $S/r03-clock.sh"   # libfaketime with a libc-malloc build (11-21); the ow reproduction runs on the iso OSD
  [r05]="$S/r05-freeze.sh"
  [r06]="$S/r06-crash-release.sh --runs 10"
  [r06x]="$S/r06-crash-release.sh --runs 2"   # make-up runs (osd.0, osd.1) after harness faults in runs 2 and 8 (11-18)
  [r07]="$S/r07-full.sh"
  [r08]="$S/r08-stray.sh"   # windows held through g06 (i), then shortened (11-19)
  [r09]="$S/r09-counters.sh"
  [r10]="$S/r10-load.sh --runs 2"
)
names=("$@"); (( ${#names[@]} )) || names=(r09 r01 r02 r05 r04 r07 r08 r10 r06)
while pgrep -f 'scenarios/r[0-9][0-9]-' >/dev/null; do sleep 30; done
last=${names[-1]}
for n in "${names[@]}"; do
  [[ $n == "$last" ]] && export RV_DEEP_FSCK_BATCH=1 || export RV_DEEP_FSCK_BATCH=0
  echo "$(date +%FT%T) start $n: ${CMD[$n]} (batch deep fsck $RV_DEEP_FSCK_BATCH)" >> /data/rc-rc-runs.txt
  ${CMD[$n]} > "/data/rc-$n-rc.log" 2>&1; rc=$?
  sudo -n chown root:root /etc/replicavault 2>/dev/null; sudo -n chmod 0755 /etc/replicavault 2>/dev/null
  echo "$(date +%FT%T) end $n: exit $rc ($(grep -E '\[rc\]:' "/data/rc-$n-rc.log" | tail -1))" >> /data/rc-rc-runs.txt
done
echo "$(date +%FT%T) all done" >> /data/rc-rc-runs.txt
