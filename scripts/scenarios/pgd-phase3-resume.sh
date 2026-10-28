#!/usr/bin/env bash
# Resume the pgd part of pgd-phase3.sh after its g07 batch stopped: osd.5
# segfaulted in OSD::tick_without_osd_lock (upstream race on superblock.maps)
# after g07 run 6, and run 7 found its PGs stale. The stopped batch is kept as a
# record; this runs a fresh g07 x10, then the rest, then the extra g03 batch
# with log-triggered kills (pgd-g03-log.sh).
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd)
cd "$D/../.."
scripts/use-build.sh pgd || exit 1
run() { echo "=== $* ($(date +%T))"; "$@" || { echo "=== FAILED: $*"; exit 1; }; }
run "$D/g07-alloc-rebuild-after-delete.sh" --runs 10
run "$D/gx-downgrade-caveat.sh"
run "$D/k02-rbd-snapshots.sh" --variant both
K02_OVERWRITE_PCT=2 run "$D/k02-rbd-snapshots.sh" --variant snaps
echo "=== $D/g03-kill-mid-delete.sh --runs 10 [trigger=log] ($(date +%T))"
G03_TRIGGER=log "$D/g03-kill-mid-delete.sh" --runs 10 || { echo "=== FAILED: g03 trigger=log"; exit 1; }
echo "=== done ($(date +%T))"
