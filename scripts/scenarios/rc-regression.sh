#!/usr/bin/env bash
# Reclaimer phase: the gate's regression list on the final rc build (RC_CRITERIA.md
# "Regression"): smoke, s01, s05, s06, z01 x3, g01, g03 x5, g06 (i), (ii'), g07 x3,
# o01, o04 x3, o06 x5 (clean manifest), o07, k01; plus r08 (Vlad, 2026-11-20, decision
# 2). RVMoveTest and RVOverwriteTest ran with the unit tests (results/rc/unit/).
# Every s/z run: disk scan of every OSD (RV_DISK_SCAN=all) and per-run fsck; a batch
# deep fsck per scenario. Stops at the first fsck failure (a STOP for Vlad); other
# failures are recorded and the batch continues. Results: results/rc/regression/ (r08:
# results/rc/, rcommon's own place).
# Windows: the scenarios' pools are new IDs, so they get the site base's [default] (2 d)
# while they run: nothing of theirs is released mid-run. After each step, every pool ID
# the step created gets RC_DROP_WINDOWS (300 s) in the site base and its pools still
# there are deleted, as rc_finish does (Vlad, 2026-11-20, decision 1). r08 does its own.
#   rc-regression.sh [step...]     default: every step in order
set -uo pipefail
cd "$(dirname "$0")"
source ../lib.sh
rv_require_cluster
[[ $(rv_build) == rc ]] || die "needs the rc build (installed: $(rv_build))"
export RV_DISK_SCAN=all
export RV_RESULTS_SUBDIR=rc/regression
RES=../../results/$RV_RESULTS_SUBDIR
mkdir -p "$RES"
RC_POLICY=${RC_POLICY:-/etc/replicavault/policy.conf}
RC_BASE=${RC_BASE:-$(dirname "$RC_POLICY")/base.conf}
RC_DROP_WINDOWS=${RC_DROP_WINDOWS:-300s 300s 0}
WORK=$(mktemp -d /tmp/rc-regression.XXXXXX)
sudo -n true 2>/dev/null || die "the policy file needs root: sudo -n must work"
[[ -r $RC_BASE ]] || die "no site base $RC_BASE"

pool_max() { ceph osd dump -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["pool_max"])'; }

# drop_pools MAX0: as rcommon's rc_drop_pools, for the pool IDs above MAX0
drop_pools() {
  local max0=$1 max ids p name
  max=$(pool_max)
  (( max > max0 )) || return 0
  ids=$(seq -s, $((max0 + 1)) "$max")
  [[ $(ceph fsid) == "$RV_EXPECTED_FSID" ]] || die "fsid mismatch: not dropping pools"
  python3 ../rcpolicymerge.py --add-pools "$ids" "$RC_DROP_WINDOWS" "$RC_BASE" > "$WORK/base-new.conf" \
    || die "base update failed"
  sudo -n install -o root -g root -m 0644 "$WORK/base-new.conf" "$RC_BASE.new"
  sudo -n mv -f "$RC_BASE.new" "$RC_BASE"
  sudo -n install -o root -g root -m 0644 "$RC_BASE" "$RC_POLICY.new"
  sudo -n mv -f "$RC_POLICY.new" "$RC_POLICY"
  echo "===== site base: pools $ids -> windows $RC_DROP_WINDOWS; base installed as the policy"
  for p in ${ids//,/ }; do
    name=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys
print("".join(x["pool_name"] for x in json.load(sys.stdin) if x["pool_id"] == int(sys.argv[1])))' "$p")
    [[ -n $name ]] || continue
    ceph osd pool rm "$name" "$name" --yes-i-really-really-mean-it >/dev/null || echo "pool rm $name failed"
  done
}

steps=("$@")
[[ ${#steps[@]} -gt 0 ]] || steps=(smoke s01 s05 s06 z01 g01 g03 g06i g06iip g07 o01 o04 o06 o07 k01 r08)
declare -A rc out
for st in "${steps[@]}"; do
  echo "===== $st ($(date +%T))"
  t0=$(date +%s)
  max0=$(pool_max)
  case $st in
    smoke)  ../smoke.sh; rc[$st]=$? ;;
    z01)    ./z01-alloc-rebuild.sh --runs 3; rc[$st]=$? ;;
    g03)    G03_TRIGGER=log ./g03-kill-mid-delete.sh --runs 5; rc[$st]=$? ;;
    g06i)   ./g06-stray-attack.sh --seq i --runs 1; rc[$st]=$? ;;
    g06iip) ./g06-stray-attack.sh --seq iip --runs 1; rc[$st]=$? ;;
    g07)    ./g07-alloc-rebuild-after-delete.sh --runs 3; rc[$st]=$? ;;
    o04)    ./o04-rados-attacker.sh --runs 3; rc[$st]=$? ;;
    o06)    ./o06-alloc-crash.sh --runs 5; rc[$st]=$? ;;
    r08)    RV_RESULTS_SUBDIR=rc ./r08-stray.sh; rc[$st]=$? ;;
    *)      ./"$(ls "$st"-*.sh)"; rc[$st]=$? ;;
  esac
  [[ $st == r08 ]] || drop_pools "$max0"
  [[ $st == smoke ]] && continue
  mapfile -t files < <(find "$RES" ../../results/rc -maxdepth 1 -name '*.json' -newermt "@$t0" | sort)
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
