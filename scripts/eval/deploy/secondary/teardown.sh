#!/usr/bin/env bash
# Tear down the second cluster on node5 (only its own daemons, data dirs, partitions on sdc
# and the rv-bk* SSD partitions). node5's /data, vstart and sdb are not touched.
#   secondary/teardown.sh --fsid <fsid>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../env.sh"
H=$SECONDARY_HOST; [[ ${1:-} == --fsid ]] || die "--fsid required"; FSID=$2
got=$(on $H "awk -F= '\$1==\"fsid\"{print \$2}' /etc/ceph/rv-eval-secondary.state")
[[ $got == "$FSID" ]] || die "secondary fsid is '$got', not $FSID"
on $H "set -e
  findmnt -n -o SOURCE /data | grep -qx /dev/sdb
  systemctl stop 'rv-ceph@*' || true; systemctl reset-failed 'rv-ceph@*' 2>/dev/null || true
  rm -rf /var/lib/ceph/mon/ceph-* /var/lib/ceph/mgr/ceph-* /var/lib/ceph/osd/ceph-* /var/lib/ceph/rgw/ceph-* /var/lib/ceph/rbd-mirror/ceph-* /var/lib/ceph/cephfs-mirror/ceph-*
  for p in /dev/disk/by-partlabel/rv-bk*; do [ -e \$p ] && wipefs -aq \$(readlink -f \$p); done
  for n in \$(sgdisk -p /dev/sda | awk '\$NF ~ /^rv-bk/ {print \$1}'); do sgdisk -d \$n /dev/sda >/dev/null; done
  sgdisk -Z /dev/sdc >/dev/null; partx -u /dev/sda; partx -u /dev/sdc
  rm -f /etc/ceph/ceph.conf /etc/ceph/ceph.client.admin.keyring /etc/ceph/rv-eval-secondary.state"
log "secondary $FSID torn down"
