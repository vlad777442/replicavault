#!/usr/bin/env bash
# Tear down the primary cluster: stop every rv-ceph daemon on node0-node4, remove MON/MGR/OSD
# data, wipe the OSD devices, remove ceph.conf, keyrings and the state file.
#   teardown.sh --fsid <fsid> [--partitions]    (--partitions also deletes the rv-* SSD partitions)
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
. "$EVAL_DEPLOY/lib-osd.sh"
FSID=; PARTS=0
while [[ $# -gt 0 ]]; do case $1 in --fsid) FSID=$2; shift 2;; --partitions) PARTS=1; shift;; *) die "usage";; esac; done
[[ -n $FSID ]] || die "--fsid required"
check_fsid "$FSID"
log "tearing down $FSID"
for h in "${ALL_PRIMARY[@]}"; do
  on "$h" "systemctl stop 'rv-ceph@*' 2>/dev/null; systemctl reset-failed 'rv-ceph@*' 2>/dev/null; true"
done
for h in "${OSD_HOSTS[@]}"; do
  host_devices_safe "$h" || die "$h devices in use"
  devs=$(on "$h" "for d in /var/lib/ceph/osd/ceph-*/block /var/lib/ceph/osd/ceph-*/block.db; do [ -L \$d ] && readlink \$d; done; true")
  for d in $devs; do wipe_dev "$h" "$d"; done
  if (( PARTS )); then
    on "$h" "for n in \$(sgdisk -p $SSD | awk '\$NF ~ /^rv-/ {print \$1}'); do sgdisk -d \$n $SSD >/dev/null; done; partx -u $SSD; udevadm settle"
  fi
done
for h in "${ALL_PRIMARY[@]}"; do
  on "$h" "rm -rf /var/lib/ceph/mon/ceph-* /var/lib/ceph/mgr/ceph-* /var/lib/ceph/osd/ceph-* /var/lib/ceph/mds/ceph-* \
    /var/lib/ceph/rgw/ceph-* /var/lib/ceph/rbd-mirror/ceph-* /var/lib/ceph/cephfs-mirror/ceph-* \
    /etc/ceph/ceph.conf /etc/ceph/ceph.client.*.keyring /etc/ceph/replicavault-policy.conf"
done
sudo mkdir -p /var/log/ceph/old && sudo bash -c "cd /var/log/ceph && for f in *.log; do [ -e \"\$f\" ] && mv \"\$f\" old/$FSID-\$f; done; true"
sudo rm -f "$STATE"
log "torn down $FSID"
