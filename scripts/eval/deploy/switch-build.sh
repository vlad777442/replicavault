#!/usr/bin/env bash
# Switch the primary cluster to another build with a rolling restart, one host at a time
# (MON, then MGR, then OSDs), noout set, waiting for quorum / OSDs up after each host.
# RC_REPORT §8 rules 3-4: an rc store must never be run by a pre-rc OSD, so rc* -> vanilla
# is refused: redeploy the OSDs instead.
#   switch-build.sh --fsid <fsid> <build>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
. "$EVAL_DEPLOY/lib-osd.sh"
FSID=; [[ $1 == --fsid ]] && { FSID=$2; shift 2; }
BUILD=${1:?build}
check_fsid "$FSID"
CUR=$(state_get build)
[[ $CUR == rc* && $BUILD == vanilla* ]] && die "refusing $CUR -> $BUILD on existing OSDs (RC_REPORT §8 rules 3-4)"
for h in "${ALL_PRIMARY[@]}"; do on "$h" "test -x /opt/ceph-$BUILD/bin/ceph-osd" || die "$h: no /opt/ceph-$BUILD"; done
ceph osd set noout >/dev/null
on "$CLIENT_HOST" "ln -sfn /opt/ceph-$BUILD /opt/ceph"
for h in "${OSD_HOSTS[@]}"; do
  on "$h" "ln -sfn /opt/ceph-$BUILD /opt/ceph"
  if on "$h" "test -d /var/lib/ceph/mon/ceph-$h"; then
    on "$h" "systemctl restart rv-ceph@mon.$h"
    for i in $(seq 1 60); do timeout 10 sudo /usr/local/bin/ceph quorum_status -f json 2>/dev/null | python3 -c "import json,sys;sys.exit('$h' not in json.load(sys.stdin)['quorum_names'])" 2>/dev/null && break; sleep 2; done
  fi
  on "$h" "test -d /var/lib/ceph/mgr/ceph-$h" && on "$h" "systemctl restart rv-ceph@mgr.$h"
  for id in $(osd_ids_on "$h"); do on "$h" "systemctl restart rv-ceph@osd.$id"; done
  for id in $(osd_ids_on "$h"); do
    for i in $(seq 1 120); do
      [[ $(ceph osd dump -f json | python3 -c "import json,sys;print([o['up'] for o in json.load(sys.stdin)['osds'] if o['osd']==$id][0])") == 1 ]] && break; sleep 2
    done
  done
  wait_clean 1800 || die "not clean after $h"
  log "$h on $BUILD"
done
ceph osd unset noout >/dev/null
sudo sed -i "s/^build=.*/build=$BUILD/" "$STATE"
wait_health_ok 600 || die "not HEALTH_OK"
log "cluster on $BUILD"
