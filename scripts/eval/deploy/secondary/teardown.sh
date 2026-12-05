#!/usr/bin/env bash
# Tear down the second cluster on node5 (only its own daemons, data dirs and the
# contents of the rv-bk* partitions; the partitions stay).
#   secondary/teardown.sh --fsid <fsid>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../env.sh"
H=$SECONDARY_HOST; [[ ${1:-} == --fsid ]] || die "--fsid required"; FSID=$2
got=$(on $H "awk -F= '\$1==\"fsid\"{print \$2}' /etc/ceph/rv-eval-secondary.state")
[[ $got == "$FSID" ]] || die "secondary fsid is '$got', not $FSID"
on $H "set -e
  systemctl stop 'rv-ceph@*' || true; systemctl reset-failed 'rv-ceph@*' 2>/dev/null || true
  rm -rf /var/lib/ceph/mon/ceph-* /var/lib/ceph/mgr/ceph-* /var/lib/ceph/osd/ceph-* /var/lib/ceph/rgw/ceph-* /var/lib/ceph/rbd-mirror/ceph-* /var/lib/ceph/cephfs-mirror/ceph-*
  for i in 0 1 2 3; do for l in rv-bk\$i rv-bkdb\$i; do p=\$(rv-part \$l) && wipefs -aq \$(readlink -f \$p); done; done
  rm -f /etc/ceph/ceph.conf /etc/ceph/ceph.client.admin.keyring /etc/ceph/rv-eval-secondary.state"
log "secondary $FSID torn down"
