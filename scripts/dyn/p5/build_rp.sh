#!/usr/bin/env bash
# Phase 5, on node0: the release build "rp" (RP_CRITERIA.md): 3b5dd4b plus ceph-patch/rp, whose tip must be $1.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/guard.sh"
R=/users/vlad777/research/replicavault; P=$R/ceph-patch; WANT=$1; cd /build/src
say() { echo "$(date +%T) $*"; }
[[ -d ceph-rp ]] || cp -a ceph-dyn ceph-rp
cd ceph-rp
f=$(ls "$P"/rp/*.patch | head -1)
export GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL
GIT_COMMITTER_NAME=$(git mailinfo /dev/null /dev/null < "$f" | sed -n 's/^Author: //p')
GIT_COMMITTER_EMAIL=$(git mailinfo /dev/null /dev/null < "$f" | sed -n 's/^Email: //p')
git checkout -q -B rp 3b5dd4b7aeeae778c7323dedda5c73beefa5e946
git am -q --committer-date-is-author-date "$P"/rp/*.patch
say "tree $(git rev-parse 'HEAD^{tree}')"
[[ $(git rev-parse 'HEAD^{tree}') == "$WANT" ]] || { say "FATAL tree is not $WANT"; exit 1; }
# the copied build directory was configured for /opt/ceph-dyn in ceph-dyn: start afresh (ccache has the objects)
[[ -e build/.rp ]] || rm -rf build
"$R/scripts/eval/build/build.sh" rp; touch build/.rp
sed -n 1,4p /opt/ceph-rp/BUILDINFO
for o in false true; do
  d=$(mktemp -d /build/ut.XXXX); say "unit tests, option $o"
  (cd "$d" && LD_LIBRARY_PATH=/opt/ceph-rp/lib:/opt/ceph-rp/lib/ceph /opt/ceph-rp/bin/ceph_test_objectstore --gtest_filter='*RV*' \
     --rv_reclaim_names_first=$o --plugin_dir /build/src/ceph-rp/build/lib) > /build/logs/units-rp-$o.txt 2>&1 && rc=0 || rc=$?
  say "units rp $o rc=$rc: $(grep -aE '^\[  (PASSED|FAILED)' /build/logs/units-rp-$o.txt | head -3 | tr '\n' ' ')"; rm -rf "$d"
done
say RPBUILDDONE
