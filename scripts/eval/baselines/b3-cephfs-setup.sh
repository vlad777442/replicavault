#!/usr/bin/env bash
# B3 for CephFS (pull): node5's read-only CephFS key for the primary. Run from node0 after
# add-cephfs.sh on both clusters and b3-install.sh.
#   b3-cephfs-setup.sh
# Creates client.b3fsread on the primary (`ceph fs authorize cephfs client.b3fsread / r`: read
# only, no snapshot rights) and appends its key to node5:/etc/ceph/primary/keyring. If
# /etc/ceph/primary/ceph.conf is missing, writes it as b3-rados-setup.sh does.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
H=$SECONDARY_HOST; C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary"
$C auth get client.b3fsread >/dev/null 2>&1 || $C fs authorize cephfs client.b3fsread / r >/dev/null
KEY=$($C auth get client.b3fsread 2>/dev/null)
MONH=$(sudo sed -n 's/^mon_host = //p' /etc/ceph/ceph.conf)
scp -q "$(dirname "$(readlink -f "$0")")/b3-cephfs-checkpoint.py" root@$H:/root/
on $H "set -e
  chmod 700 /root/b3-cephfs-checkpoint.py
  install -d -m 700 /etc/ceph/primary; umask 077
  [ -s /etc/ceph/primary/ceph.conf ] || printf '# the primary cluster, read-only for B3\n[global]\nfsid = %s\nmon_host = %s\nkeyring = /etc/ceph/primary/keyring\n' '$FSID' '$MONH' > /etc/ceph/primary/ceph.conf
  touch /etc/ceph/primary/keyring
  grep -q 'client.b3fsread' /etc/ceph/primary/keyring || cat >> /etc/ceph/primary/keyring <<'EOK'
$KEY
EOK
"
log "client.b3fsread (read-only CephFS) for node5"
