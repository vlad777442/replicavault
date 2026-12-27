#!/usr/bin/env bash
# The dyn regression (CLAUDE.md Phase 3): every unit test, smoke, r01, r04, r05, r06 x3, o04,
# g01, on the dyn build. Pools are in fixed mode unless the policy file has a dynamic section.
#   scripts/dyn/regress.sh NAME [STEP...]     results in results/dyn/regression-NAME/
# Steps: units smoke r01 r04 r05 r06 o04 g01 (default: all, in that order). A failing step is
# logged and the next one runs.
set -uo pipefail
HERE=$(dirname "$(readlink -f "$0")"); ROOT=$(cd "$HERE/../.." && pwd)
source "$HERE/env.sh"; rv_require_cluster
name=${1:?usage: $0 NAME [STEP...]}; shift
OUTD=$ROOT/results/dyn/regression-$name; mkdir -p "$OUTD"
export RV_RESULTS_SUBDIR=dyn/regression-$name RC_RESULTS_SUBDIR=dyn/regression-$name OW_EPOCH_S=$(ceph tell osd.0 config get rv_epoch_seconds -f json | python3 -c "import json,sys; print(json.load(sys.stdin)[\"rv_epoch_seconds\"])") RC_COT=$CEPH_BUILD/bin/ceph-objectstore-tool RC_POLICY=/etc/ceph/replicavault-policy.conf
# r01, r06, o04 and others compute with epoch = wall time / rv_epoch_seconds. After a run with
# shorter epochs the numbers continue from the higher ones for good (BlueStore.cc, epoch_min):
# then only a fresh cluster will do.
for n in $(osd_ids); do
  ceph tell "osd.$n" rv clock dump -f json 2>/dev/null | python3 -c '
import json, sys, time
c = json.load(sys.stdin); w = int(time.time() // c["epoch_seconds"])
sys.exit(c["epoch_wall"] and abs(c["epoch"] - w) > 1)' \
    || die "osd.$n: its epoch number does not follow the wall clock; the regression needs a fresh cluster"
done
# the earlier phases' scripts call the scan tools *.ow (the tree they were built from): here
# that is the dyn tree's own tools
for t in ceph-objectstore-tool ceph-bluestore-tool; do ln -sfn "$(readlink -f "$CEPH_BUILD/bin/$t")" "$CEPH_BUILD/bin/$t.ow"; done
# the unit tests must not read the cluster's ceph.conf (lib.sh exports CEPH_CONF)
steps=("$@"); [[ ${#steps[@]} -gt 0 ]] || steps=(units smoke r01 r04 r05 r06 o04 g01)
S=$ROOT/scripts/scenarios
for s in "${steps[@]}"; do
  log "regression $name: $s"; t=$SECONDS
  case $s in
    units) d=$(mktemp -d /data/dyn/ut.XXXX); (cd "$d" && env -u CEPH_CONF /data/ceph/build/bin/ceph_test_objectstore --gtest_filter='*RV*' \
             --plugin_dir /data/ceph/build/lib) > "$OUTD/unit-tests.txt" 2>&1; rc=$?; rm -r "$d" ;;
    smoke) RV_RESULTS_SUBDIR=$RV_RESULTS_SUBDIR "$HERE/smoke.sh"; rc=$? ;;
    r01) "$S/r01-expiry.sh"; rc=$? ;;
    r04) "$S/r04-policy.sh"; rc=$? ;;
    r05) "$S/r05-freeze.sh"; rc=$? ;;
    r06) "$S/r06-crash-release.sh" --runs 3; rc=$? ;;
    o04) "$S/o04-rados-attacker.sh"; rc=$? ;;
    g01) "$S/g01-pool-delete.sh"; rc=$? ;;
    *) log "unknown step $s"; rc=2 ;;
  esac
  echo "$(date -u +%FT%TZ) $s rc=$rc $((SECONDS - t)) s" >> "$OUTD/steps.txt"
  log "regression $name: $s rc=$rc in $((SECONDS - t)) s"
done
