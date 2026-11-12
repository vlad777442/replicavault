#!/usr/bin/env bash
# Overwrite-retention spike: the gate's regression list on the ow build
# (OW_CRITERIA.md "Regression"): smoke, s01, s05, s06, z01 x3, g01, g07 x3. The 10
# RVMoveTest cases ran with the unit tests (results/ow/unit/).
# Every s/z run: disk scan of every OSD (RV_DISK_SCAN=all) and per-run fsck; a batch
# deep fsck per scenario. Stops at the first fsck failure (a STOP for Vlad); other
# failures are recorded and the batch continues. Results: results/ow/regression/.
#   ow-regression.sh [step...]     default: every step in order
set -uo pipefail
cd "$(dirname "$0")"
source ../lib.sh
rv_require_cluster
[[ $(rv_build) == ow ]] || die "needs the ow build (installed: $(rv_build))"
export RV_DISK_SCAN=all
export RV_RESULTS_SUBDIR=ow/regression
RES=../../results/$RV_RESULTS_SUBDIR
mkdir -p "$RES"
steps=("$@")
[[ ${#steps[@]} -gt 0 ]] || steps=(smoke s01 s05 s06 z01 g01 g07)
declare -A rc out
for st in "${steps[@]}"; do
  echo "===== $st ($(date +%T))"
  t0=$(date +%s)
  case $st in
    smoke) ../smoke.sh; rc[$st]=$? ;;
    z01)   ./z01-alloc-rebuild.sh --runs 3; rc[$st]=$? ;;
    g07)   ./g07-alloc-rebuild-after-delete.sh --runs 3; rc[$st]=$? ;;
    *)     ./"$(ls "$st"-*.sh)"; rc[$st]=$? ;;
  esac
  [[ $st == smoke ]] && continue
  mapfile -t files < <(find "$RES" -maxdepth 1 -name '*.json' -newermt "@$t0" | sort)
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
