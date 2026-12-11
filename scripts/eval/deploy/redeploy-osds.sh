#!/usr/bin/env bash
# Fresh OSDs, same MONs/MGRs/fsid (ground rule 6: no system inherits another's
# fragmentation or vault). Deletes every pool (the .mgr pool comes back by itself), purges and
# wipes every OSD, recreates them on the same devices with the current build and profile.
#   redeploy-osds.sh --fsid <fsid> [--profile <profile>] [--build <build>]
# --build switches every primary node's /opt/ceph to that build after the old OSDs are purged
# and wiped, so no OSD store of one build is ever opened by another (RC_REPORT §8 rules 3-4,
# which switch-build.sh enforces by refusing rc -> vanilla); the MONs restart one at a time on
# it, the MGRs and the new OSDs start on it. The rc patches touch no MON or MGR code.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
. "$EVAL_DEPLOY/lib-osd.sh"
FSID=; PROFILE=; BUILD=
while [[ $# -gt 0 ]]; do case $1 in --fsid) FSID=$2; shift 2;; --profile) PROFILE=$2; shift 2;; --build) BUILD=$2; shift 2;; *) die "usage";; esac; done
[[ -n $FSID ]] || die "--fsid required"
check_fsid "$FSID"
CONFIG=$(state_get config)
if [[ -n $BUILD ]]; then for h in "${ALL_PRIMARY[@]}"; do on "$h" "test -x /opt/ceph-$BUILD/bin/ceph-osd" || die "$h: no /opt/ceph-$BUILD"; done; fi
if [[ -n $PROFILE ]]; then "$EVAL_DEPLOY/set-profile.sh" --fsid "$FSID" --no-restart "$PROFILE"; fi
del_pools() {
  ceph config set mon mon_allow_pool_delete true
  for p in $(ceph osd pool ls); do ceph osd pool rm "$p" "$p" --yes-i-really-really-mean-it; done
  ceph config rm mon mon_allow_pool_delete
}
for h in "${OSD_HOSTS[@]}"; do
  for id in $(osd_ids_on "$h"); do
    on "$h" "systemctl stop rv-ceph@osd.$id"
    ceph osd purge "$id" --yes-i-really-mean-it
    devs=$(on "$h" "readlink /var/lib/ceph/osd/ceph-$id/block; readlink /var/lib/ceph/osd/ceph-$id/block.db || true")
    for d in $devs; do wipe_dev "$h" "$d"; done
    on "$h" "rm -rf /var/lib/ceph/osd/ceph-$id"
  done
done
# A pool created while no OSD exists never gets its PGs created: they stay unknown, and
# osd.N holds no PG (c1 r1, attempts 1 and 3: the RGW pools, then .mgr recreated by the
# running MGR). So nothing that recreates pools runs between the deletion and the new OSDs:
# the pools are deleted only after the purge (`osd purge` needs a MGR), with the MGRs stopped,
# and the MGRs start after the new OSDs are up (RGW: the caller stops it).
for h in "${MGR_HOSTS[@]}"; do on "$h" "systemctl stop rv-ceph@mgr.$h"; done
if [[ -n $BUILD && $BUILD != $(state_get build) ]]; then
  [[ -z $(ceph osd ls) ]] || die "OSDs left before the build switch: $(ceph osd ls | xargs)"
  for h in "${ALL_PRIMARY[@]}"; do on "$h" "ln -sfn /opt/ceph-$BUILD /opt/ceph"; done
  for h in "${MON_HOSTS[@]}"; do
    on "$h" "systemctl restart rv-ceph@mon.$h"
    for i in $(seq 1 60); do timeout 10 sudo /usr/local/bin/ceph quorum_status -f json 2>/dev/null | python3 -c "import json,sys;sys.exit('$h' not in json.load(sys.stdin)['quorum_names'])" 2>/dev/null && break; sleep 2; done
  done
  sudo sed -i "s/^build=.*/build=$BUILD/" "$STATE"
  log "MONs on $BUILD; MGRs and new OSDs start on it"
fi
del_pools
pids=()
for h in "${OSD_HOSTS[@]}"; do
  ( config_devsets "$CONFIG" "$h" | while read -r blk db; do id=$(create_osd "$h" "$blk" "$db" </dev/null); log "$h osd.$id"; done ) & pids+=($!)
done
for p in "${pids[@]}"; do wait "$p" || die "OSD creation failed"; done
wait_osds_up $(( ${#OSD_HOSTS[@]} * $([[ $CONFIG == B ]] && echo 1 || echo 2) )) || die "OSDs not up"
# anything created in the gap anyway (a client the caller did not stop) is deleted again
[[ -z $(ceph osd pool ls) ]] || { log "pools created while there were no OSDs: $(ceph osd pool ls | xargs); deleting"; del_pools; }
# the .mgr pool was deleted: start the MGRs so that they recreate it and reopen their database
for h in "${MGR_HOSTS[@]}"; do on "$h" "systemctl restart rv-ceph@mgr.$h"; done
for i in $(seq 1 60); do [[ $(ceph osd pool ls) == *.mgr* ]] && break; sleep 3; done
wait_clean 300 || die "not clean"
sudo sed -i "s/^redeployed=.*//; \$a redeployed=$(date -u +%FT%TZ)" "$STATE"
wait_health_ok 900 || die "not HEALTH_OK"
log "OSDs redeployed"
