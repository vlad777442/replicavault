#!/usr/bin/env bash
# PG-destruction phase, Phase 0 step 5: reproduce the zc baseline on the new node.
#   smoke; s01, s05, s06 (default run counts); c01 x5 at --max-delay 0.04; z01 x3.
# Same per-run checks as the zc regression (RV_DISK_SCAN=all, per-run fsck of every
# OSD, batch deep fsck per scenario). Results under results/pgd/baseline/.
#   scripts/scenarios/pgd-baseline.sh [step...]     default: all steps in order
set -uo pipefail
cd "$(dirname "$0")"
export RV_DISK_SCAN=all
export RV_RESULTS_SUBDIR=pgd/baseline
steps=("$@")
[[ ${#steps[@]} -gt 0 ]] || steps=(smoke s01 s05 s06 c01s z01)
declare -A rc
for st in "${steps[@]}"; do
  echo "===== $st ($(date +%T))"
  case $st in
    smoke) ../smoke.sh; rc[$st]=$? ;;
    c01s)  ./c01-crash-under-deletes.sh --runs 5 --max-delay 0.04; rc[$st]=$? ;;
    z01)   ./z01-alloc-rebuild.sh --runs 3; rc[$st]=$? ;;
    *)     ./"$(ls "$st"-*.sh)"; rc[$st]=$? ;;
  esac
  echo "===== $st rc=${rc[$st]} ($(date +%T))"
done
echo "===== summary"
for st in "${steps[@]}"; do echo "$st rc=${rc[$st]}"; done
