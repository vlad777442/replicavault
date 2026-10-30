#!/usr/bin/env bash
# PGD Phase 3 full regression on the final pgd build (01d1398: retired collections,
# sole-owner unshare, stray retention, recovery deletes on every holder), then g05.
#   Gate list (PGD_CRITERIA.md): smoke, s01-s12, a01-a05, c01s x30, c03s x10,
#   c04 A s x10, c04 B s x10, z01 x10, z02 x3, z03 (compression: s01, s05, s06,
#   c01s x10), z04 x2, z05 x2, z06 (1 h), k01, k02 (25 % snaps + control, 2 % snaps);
#   the pool-deletion gate again on this build: g01 x3, g02 x3, g03 x10 (log-triggered
#   kills), g04 x3, g07 x10; then g05 (100k objects) x2 on vanilla and x2 on pgd.
# Every s/a/c/z scenario run: disk scan of every OSD (RV_DISK_SCAN=all) and per-run fsck;
# a batch deep fsck per scenario. Stops at the first fsck failure (a STOP for Vlad);
# other failures are recorded and the batch continues. Results: results/pgd/regression/.
#   pgd-regression.sh [step...]     default: every step in order
set -uo pipefail
cd "$(dirname "$0")"
source ../lib.sh
export RV_DISK_SCAN=all
export RV_RESULTS_SUBDIR=pgd/regression
RES=../../results/$RV_RESULTS_SUBDIR
mkdir -p "$RES/logs"
steps=("$@")
[[ ${#steps[@]} -gt 0 ]] || steps=(build-pgd smoke s01 s02 s03 s04 s05 s06 s07 s08 s09 s10 s11 s12
                                   a01 a02 a03 a04 a05 c01s c03s c04As c04Bs z01 z02 z03 z04 z05 z06
                                   k01 k02 k02b g01 g02 g03 g04 g07 build-vanilla g05v build-pgd g05)
declare -A rc out
for st in "${steps[@]}"; do
  echo "===== $st ($(date +%T))"
  t0=$(date +%s)
  case $st in
    build-pgd)     ../use-build.sh pgd 2>&1 | tail -1; rc[$st]=${PIPESTATUS[0]}
                   [[ ${rc[$st]} == 0 ]] || { echo "===== build switch failed: STOP"; break; }; continue ;;
    build-vanilla) ../use-build.sh vanilla 2>&1 | tail -1; rc[$st]=${PIPESTATUS[0]}
                   [[ ${rc[$st]} == 0 ]] || { echo "===== build switch failed: STOP"; break; }; continue ;;
    smoke) ../smoke.sh; rc[$st]=$? ;;
    c01s)  ./c01-crash-under-deletes.sh --runs 30 --max-delay 0.04; rc[$st]=$? ;;
    c03s)  ./c03-retainer-out-during-deletes.sh --runs 10 --max-delay 0.04; rc[$st]=$? ;;
    c04As) ./c04-primary-failure.sh --variant A --runs 10 --max-delay 0.04; rc[$st]=$? ;;
    c04Bs) ./c04-primary-failure.sh --variant B --runs 10 --max-delay 0.04; rc[$st]=$? ;;
    z01)   ./z01-alloc-rebuild.sh --runs 10; rc[$st]=$? ;;
    z02)   ./z02-shared-blob-fallback.sh --runs 3; rc[$st]=$? ;;
    z03)
      ceph osd pool set rvtest compression_mode force >/dev/null
      ceph osd pool set rvtest compression_algorithm snappy >/dev/null
      ceph df detail -f json > "$RES/logs/z03-df-before-$(date +%Y%m%dT%H%M%S).json"
      rc[$st]=0
      for s in s01-kill-primary-before-delete s05-deep-scrub-with-vault s06-recreate-after-delete; do
        echo "===== z03 $s ($(date +%T))"
        RV_COMPRESSIBLE=1 RV_RESULTS_SUBDIR=pgd/regression/z03 ./"$s".sh || rc[$st]=$?
      done
      echo "===== z03 c01s x10 ($(date +%T))"
      RV_COMPRESSIBLE=1 RV_RESULTS_SUBDIR=pgd/regression/z03 ./c01-crash-under-deletes.sh --runs 10 --max-delay 0.04 \
        || rc[$st]=$?
      ceph df detail -f json > "$RES/logs/z03-df-after-$(date +%Y%m%dT%H%M%S).json"
      ceph osd pool set rvtest compression_mode none >/dev/null 2>&1 ;;
    z04)   ./z04-restore.sh --runs 2; rc[$st]=$? ;;
    z05)   ./z05-omap-heavy.sh --runs 2; rc[$st]=$? ;;
    z06)   SOAK_S=3600 ./z06-soak.sh; rc[$st]=$? ;;
    k01)   ./k01-backdated-delete.sh; rc[$st]=$? ;;
    k02)   ./k02-rbd-snapshots.sh --variant both; rc[$st]=$? ;;
    k02b)  K02_OVERWRITE_PCT=2 ./k02-rbd-snapshots.sh --variant snaps; rc[$st]=$? ;;
    g01)   ./g01-pool-delete.sh --runs 3; rc[$st]=$? ;;
    g02)   ./g02-osd-down-during-delete.sh --runs 3; rc[$st]=$? ;;
    g03)   G03_TRIGGER=log ./g03-kill-mid-delete.sh --runs 10; rc[$st]=$? ;;
    g04)   ./g04-pool-delete-snapshots.sh --runs 3; rc[$st]=$? ;;
    g07)   ./g07-alloc-rebuild-after-delete.sh --runs 10; rc[$st]=$? ;;
    g05v|g05) ./g05-scale.sh --runs 2; rc[$st]=$? ;;
    *)     ./"$(ls "$st"-*.sh)"; rc[$st]=$? ;;
  esac
  [[ $st == smoke ]] && continue
  # result files this step wrote; stop on any fsck failure in them
  mapfile -t files < <(find "$RES" -maxdepth 2 -name '*.json' -newermt "@$t0" | sort)
  out[$st]="${files[*]:-}"
  for f in "${files[@]}"; do
    if python3 - "$f" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
if not isinstance(r, dict) or "runs" not in r:
    sys.exit(1)
bad = [x.get("run") for x in r["runs"] if isinstance(x, dict) and x.get("fsck_all", {}).get("pass") is False]
deep = (r.get("batch_deep_fsck") or {}).get("pass")
sys.exit(0 if bad or deep is False else 1)
EOF
    then
      echo "===== FSCK FAILURE in $st ($f): STOP"
      break 2
    fi
  done
done
echo "===== summary ($(date +%T))"
for st in "${steps[@]}"; do
  [[ -n ${rc[$st]+x} ]] || { echo "$st: not run"; continue; }
  echo "$st: $([[ ${rc[$st]} == 0 ]] && echo pass || echo "FAIL (rc=${rc[$st]})") ${out[$st]:-}"
done
