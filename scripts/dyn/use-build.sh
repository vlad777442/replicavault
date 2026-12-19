#!/usr/bin/env bash
# Install a ceph-osd build on the dyn cluster and restart every OSD with it.
#   scripts/dyn/use-build.sh rc-eval    the saved baseline, 8fa1b44
#   scripts/dyn/use-build.sh dyn        what /data/ceph/build has now (its tree must be committed)
set -euo pipefail
source "$(dirname "$0")/env.sh"
b=${1:?usage: $0 rc-eval|dyn}; B=$CEPH_BUILD/bin
rv_require_cluster
if [[ $b == dyn ]]; then
  git -C /data/ceph diff --quiet HEAD -- src ':!src/qatzip' || die "/data/ceph has uncommitted changes"
  c=$(git -C /data/ceph rev-parse HEAD)
  cp /data/ceph/build/bin/ceph-osd "$B/ceph-osd.dyn.tmp"; mv "$B/ceph-osd.dyn.tmp" "$B/ceph-osd.dyn"; echo "$c" > "$B/ceph-osd.dyn.commit"
fi
[[ -x $B/ceph-osd.$b ]] || die "no build $b"
wait_clean 300 || die "not clean"
cp "$B/ceph-osd.$b" "$B/ceph-osd.new"; mv "$B/ceph-osd.new" "$B/ceph-osd"
printf '%s %s %s\n' "$b" "$(cat "$B/ceph-osd.$b.commit")" "$(sha256sum "$B/ceph-osd" | cut -c1-16)" > "$B/ceph-osd.build"
for n in $(osd_ids); do kill_osd "$n" TERM; restart_osd "$n"; wait_clean 600 || die "not clean after osd.$n"; done
rv_check_osd_binaries || die "stale binary"
log "all OSDs run $(cat "$B/ceph-osd.build")"
