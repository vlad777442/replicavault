#!/usr/bin/env bash
# Switch every OSD of the vstart cluster to the vanilla, pilot (rv), phase 2 (p2) or
# zero-copy (zc: RV_VAULT_MODE=rename; zccopy: same branch, RV_VAULT_MODE=copy) or
# PG-destruction (pgd: branch replicavault-pgd, rename mode) or overwrite-retention spike
# (ow: branch replicavault-ow; retention itself needs rv_overwrite_retention=true, a
# startup option) or reclaimer (rc: branch replicavault-rc; it releases only what the
# root-owned policy file makes due) ceph-osd. pgd-<commit> is an earlier pgd build kept for comparison
# (pgd-83219fc: before stray retention).
#
#   scripts/use-build.sh vanilla|rv|p2|zc|zccopy|pgd|pgd-<commit>|ow|rc
#
# Installs bin/ceph-osd.<build> as bin/ceph-osd (by rename, so running daemons are
# unaffected until restarted), records the build in bin/ceph-osd.build, then restarts
# the OSDs one at a time and waits for clean after each. rv_build (lib.sh) reports
# the recorded build, and every result file carries it.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

build=${1:-}
case $build in
  vanilla) commit=c92aebb279828e9c3c1f5d24613efca272649e62 ;;
  rv)      commit=$(git -C "$CEPH_BUILD/.." rev-parse replicavault-pilot) ;;
  p2)      commit=$(git -C "$CEPH_BUILD/.." rev-parse replicavault-p2) ;;
  zc|zccopy) commit=$(git -C /data/ceph rev-parse "${RV_ZC_REF:-replicavault-zc}") ;;
  # the commit bin/ceph-osd.pgd[-*] was built from (recorded when it was saved)
  pgd|pgd-*|ow|ow-*|rc|rc-*) commit=$(cat "$CEPH_BUILD/bin/ceph-osd.$build.commit") ;;
  *) die "usage: $0 vanilla|rv|p2|zc|zccopy|pgd|pgd-<commit>|ow|rc" ;;
esac
src=$CEPH_BUILD/bin/ceph-osd.$build
[[ -x $src ]] || die "$src not built"

rv_require_cluster
wait_clean 300 || die "cluster not clean before switching"
cp "$src" "$CEPH_BUILD/bin/ceph-osd.new"
mv "$CEPH_BUILD/bin/ceph-osd.new" "$CEPH_BUILD/bin/ceph-osd"
printf '%s %s %s\n' "$build" "$commit" "$(sha256sum "$src" | cut -c1-16)" > "$CEPH_BUILD/bin/ceph-osd.build"
log "installed $build ($commit)"

for n in $(osd_ids); do
  kill_osd "$n" TERM
  restart_osd "$n"
  wait_clean 300 || die "not clean after restarting osd.$n"
done
rv_check_osd_binaries || die "some OSD still runs a stale binary"
log "all OSDs running $(rv_build)"
