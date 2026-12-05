#!/usr/bin/env bash
# B1 for CephFS: the mgr snap_schedule module (Ceph's own scheduler). Run from node0.
#   b1-cephfs.sh add <path> <interval> <keep>    e.g. /wl 15m 4  (or 1h); keeps the newest <keep>
#   b1-cephfs.sh remove <path>
# Minute intervals need mgr/snap_schedule/allow_m_granularity = true (set here). Snapshots are
# named scheduled-<UTC time>; their creation time is the source time of a restore.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary"
case ${1:-} in
add)
  P=${2:?path}; IV=${3:?interval}; K=${4:?keep}; U=${IV: -1}
  $C mgr module enable snap_schedule
  $C config set mgr mgr/snap_schedule/allow_m_granularity true
  $C fs snap-schedule add "$P" "$IV" --fs cephfs
  $C fs snap-schedule retention add "$P" "$U" "$K" --fs cephfs
  $C fs snap-schedule status "$P" --fs cephfs ;;
remove)
  $C fs snap-schedule remove "${2:?path}" --fs cephfs ;;
*) die "usage: b1-cephfs.sh add <path> <interval> <keep> | remove <path>" ;;
esac
