#!/usr/bin/env bash
# Fresh OSDs, same MONs/MGRs/fsid (ground rule 6: no system inherits another's
# fragmentation or vault). Deletes every pool (the .mgr pool comes back by itself), purges and
# wipes every OSD, recreates them on the same devices with the current build and profile.
#   redeploy-osds.sh --fsid <fsid> [--profile <profile>]
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
. "$EVAL_DEPLOY/lib-osd.sh"
FSID=; PROFILE=
while [[ $# -gt 0 ]]; do case $1 in --fsid) FSID=$2; shift 2;; --profile) PROFILE=$2; shift 2;; *) die "usage";; esac; done
[[ -n $FSID ]] || die "--fsid required"
check_fsid "$FSID"
CONFIG=$(state_get config)
if [[ -n $PROFILE ]]; then "$EVAL_DEPLOY/set-profile.sh" --fsid "$FSID" --no-restart "$PROFILE"; fi
ceph config set mon mon_allow_pool_delete true
for p in $(ceph osd pool ls); do ceph osd pool rm "$p" "$p" --yes-i-really-really-mean-it; done
ceph config rm mon mon_allow_pool_delete
for h in "${OSD_HOSTS[@]}"; do
  for id in $(osd_ids_on "$h"); do
    on "$h" "systemctl stop rv-ceph@osd.$id"
    ceph osd purge "$id" --yes-i-really-mean-it
    devs=$(on "$h" "readlink /var/lib/ceph/osd/ceph-$id/block; readlink /var/lib/ceph/osd/ceph-$id/block.db || true")
    for d in $devs; do wipe_dev "$h" "$d"; done
    on "$h" "rm -rf /var/lib/ceph/osd/ceph-$id"
  done
done
pids=()
for h in "${OSD_HOSTS[@]}"; do
  ( config_devsets "$CONFIG" "$h" | while read -r blk db; do id=$(create_osd "$h" "$blk" "$db" </dev/null); log "$h osd.$id"; done ) & pids+=($!)
done
for p in "${pids[@]}"; do wait "$p" || die "OSD creation failed"; done
wait_osds_up $(( ${#OSD_HOSTS[@]} * $([[ $CONFIG == A ]] && echo 2 || echo 1) )) || die "OSDs not up"
# the .mgr pool was deleted: restart the MGRs so that they recreate it and reopen their database
for h in "${MGR_HOSTS[@]}"; do on "$h" "systemctl restart rv-ceph@mgr.$h"; done
for i in $(seq 1 60); do [[ $(ceph osd pool ls) == *.mgr* ]] && break; sleep 3; done
wait_clean 300 || die "not clean"
sudo sed -i "s/^redeployed=.*//; \$a redeployed=$(date -u +%FT%TZ)" "$STATE"
wait_health_ok 900 || die "not HEALTH_OK"
log "OSDs redeployed"
