#!/usr/bin/env bash
# Runner for the stray-retention tests (Vlad's g06 decisions, 2026-10-30;
# notes/pgd/stray-retention.md). Sequential, one build at a time:
#   1. pgd-83219fc (before stray retention): g06 ii' x1, to show the gap the change closes
#   2. vanilla: g06 ii' x5, g06b x1 (script validation)
#   3. pgd (01d1398): g06 i, ii, ii' x5 each; g06b x5
# Each step's exit status and result line go to the log; a failing step does not stop
# the runner, except a failed build switch.
#   pgd-stray.sh [first-step]   (resume from step 1, 2 or 3)
set -uo pipefail
HERE=$(dirname "$(readlink -f "$0")")
source "$HERE/../lib.sh"
FROM=${1:-1}

step() {  # step NAME CMD...
  local name=$1; shift
  log "=== $name: $*"
  "$@"
  log "=== $name: exit $?"
}
switch() { "$HERE/../use-build.sh" "$1" || die "use-build $1 failed"; }

if (( FROM <= 1 )); then
  switch pgd-83219fc
  step "83219fc g06 iip" "$HERE/g06-stray-attack.sh" --seq iip --runs 1
fi
if (( FROM <= 2 )); then
  switch vanilla
  step "vanilla g06 iip" "$HERE/g06-stray-attack.sh" --seq iip
  step "vanilla g06b" "$HERE/g06b-stray-cost.sh" --runs 1
fi
if (( FROM <= 3 )); then
  switch pgd
  step "pgd g06 i" "$HERE/g06-stray-attack.sh" --seq i
  step "pgd g06 ii" "$HERE/g06-stray-attack.sh" --seq ii
  step "pgd g06 iip" "$HERE/g06-stray-attack.sh" --seq iip
  step "pgd g06b" "$HERE/g06b-stray-cost.sh"
fi
log "=== runner done"
