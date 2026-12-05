#!/usr/bin/env bash
# Tear down the primary cluster: stop every rv-ceph daemon on node0-node4, remove MON/MGR/OSD
# data, wipe the OSD devices, remove ceph.conf, keyrings and the state file.
#   teardown.sh --fsid <fsid>        (partitions stay: prep-disks.sh owns the layout)
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
. "$EVAL_DEPLOY/lib-osd.sh"
FSID=
while [[ $# -gt 0 ]]; do case $1 in --fsid) FSID=$2; shift 2;; *) die "usage";; esac; done
[[ -n $FSID ]] || die "--fsid required"
check_fsid "$FSID"
log "tearing down $FSID"
for h in "${ALL_PRIMARY[@]}"; do
  on "$h" "systemctl stop 'rv-ceph@*' 2>/dev/null; systemctl reset-failed 'rv-ceph@*' 2>/dev/null
    rm -f /etc/systemd/system/multi-user.target.wants/rv-ceph@*.service; systemctl daemon-reload; true"
done
for h in "${OSD_HOSTS[@]}"; do
  on "$h" "command -v rv-b5 >/dev/null && rv-b5 teardown; true"   # B5's LVM layer, if any
  host_devices_safe "$h" || die "$h devices in use"
  # every OSD partition of either config, by GPT name: an OSD's own link may point at a
  # by-partlabel path that udev has dropped (lib-osd.sh)
  for l in $PL_HDD0 $PL_HDD1 $PL_DB0 $PL_DB1 $PL_FLASH; do wipe_dev "$h" "$l"; done
done
for h in "${ALL_PRIMARY[@]}"; do
  on "$h" "rm -rf /var/lib/ceph/mon/ceph-* /var/lib/ceph/mgr/ceph-* /var/lib/ceph/osd/ceph-* /var/lib/ceph/mds/ceph-* \
    /var/lib/ceph/rgw/ceph-* /var/lib/ceph/radosgw/ceph-* /var/lib/ceph/rbd-mirror/ceph-* /var/lib/ceph/cephfs-mirror/ceph-* \
    /etc/ceph/ceph.conf /etc/ceph/ceph.client.*.keyring /etc/ceph/replicavault-policy.conf"
done
sudo mkdir -p /var/log/ceph/old && sudo bash -c "cd /var/log/ceph && for f in *.log; do [ -e \"\$f\" ] && mv \"\$f\" old/$FSID-\$f; done; true"
sudo rm -f "$STATE"
log "torn down $FSID"
