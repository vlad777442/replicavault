#!/usr/bin/env bash
# PG-destruction phase, Phase 1: the new scenarios k01 and k02, vanilla first, then zc.
#   vanilla: k01 x1, k02 snaps + control (scenario sanity; vault checks skipped)
#   zc:      k01 x3, k02 snaps + control (25 % overwrite), k02 snaps at 2 % overwrite
# Results under results/pgd/. Leaves the cluster on zc.
set -uo pipefail
cd "$(dirname "$0")"
declare -a summary
step() { local name=$1; shift; echo "===== $name ($(date +%T))"; "$@"; local rc=$?
         echo "===== $name rc=$rc ($(date +%T))"; summary+=("$name rc=$rc"); }
step use-vanilla        ../use-build.sh vanilla
step k01-vanilla        ./k01-backdated-delete.sh --runs 1
step k02-vanilla        ./k02-rbd-snapshots.sh --variant both
step use-zc             ../use-build.sh zc
step k01-zc             ./k01-backdated-delete.sh
step k02-zc             ./k02-rbd-snapshots.sh --variant both
step k02-zc-ow2         env K02_OVERWRITE_PCT=2 ./k02-rbd-snapshots.sh --variant snaps
echo "===== summary"; printf '%s\n' "${summary[@]}"
