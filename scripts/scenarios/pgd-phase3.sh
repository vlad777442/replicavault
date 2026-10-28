#!/usr/bin/env bash
# PGD Phase 3 pool-deletion scenarios, vanilla first (CLAUDE.md rule 8), then pgd.
#
#   pgd-phase3.sh vanilla   g02 x1, g03 x3 (+ calibration), g04 x1, g07 x2 (no full fill)
#   pgd-phase3.sh pgd       g01 x3, g02 x3, g03 x12, g04 x3, g07 x10, gx (downgrade caveat), then k02 (snaps +
#                           control at 25 % overwrite, snaps at 2 %) for the sole-owner unshare
# (g01 vanilla is run on its own first.) Results: results/pgd/. A scenario that
# reports a lost or mismatched entry stops itself; this runner then stops too.
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd)
R=$D/../..
build=${1:?usage: $0 vanilla|pgd}
cd "$R"
scripts/use-build.sh "$build" || exit 1
run() { echo "=== $* ($(date +%T))"; "$@" || { echo "=== FAILED: $*"; exit 1; }; }
if [[ $build == vanilla ]]; then
  run "$D/g02-osd-down-during-delete.sh" --runs 1
  run "$D/g03-kill-mid-delete.sh" --runs 3
  run "$D/g04-pool-delete-snapshots.sh" --runs 1
  G07_FULL_RUNS="" run "$D/g07-alloc-rebuild-after-delete.sh" --runs 2
else
  run "$D/g01-pool-delete.sh" --runs 3
  run "$D/g02-osd-down-during-delete.sh" --runs 3
  run "$D/g03-kill-mid-delete.sh" --runs 12
  run "$D/g04-pool-delete-snapshots.sh" --runs 3
  run "$D/g07-alloc-rebuild-after-delete.sh" --runs 10
  run "$D/gx-downgrade-caveat.sh"
  run "$D/k02-rbd-snapshots.sh" --variant both
  K02_OVERWRITE_PCT=2 run "$D/k02-rbd-snapshots.sh" --variant snaps
fi
echo "=== done ($(date +%T))"
