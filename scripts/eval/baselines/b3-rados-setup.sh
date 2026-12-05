#!/usr/bin/env bash
# B3 for raw librados pools: node5's read-only key for the primary. Run from node0.
#   b3-rados-setup.sh <pool> [<pool> ...]
# Sets client.b3export's caps to read exactly these pools (mon 'allow r'), writes the
# primary's fsid and mon addresses (ceph.conf, rewritten) and that key (client.b3export.keyring)
# to node5:/etc/ceph/primary/ (root 0700), and creates
# node5's locked bucket b3-rados if needed (b3-rgw-setup.sh must have run).
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
H=$SECONDARY_HOST; C="sudo /usr/local/bin/ceph"
[[ $# -ge 1 ]] || die "usage: b3-rados-setup.sh <pool> ..."
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary"
OSDCAP=$(printf 'allow r pool=%s, ' "$@"); OSDCAP=${OSDCAP%, }
$C auth get client.b3export >/dev/null 2>&1 || $C auth get-or-create client.b3export mon 'allow r' osd "$OSDCAP" >/dev/null
$C auth caps client.b3export mon 'allow r' osd "$OSDCAP" >/dev/null 2>&1
KEY=$($C auth get client.b3export 2>/dev/null)
MONH=$(sudo sed -n 's/^mon_host = //p' /etc/ceph/ceph.conf)
on $H "set -e
  install -d -m 700 /etc/ceph/primary; umask 077
  printf '# the primary cluster, read-only for B3 (b3-*-setup.sh); one keyring per user\n[global]\nfsid = %s\nmon_host = %s\nkeyring = /etc/ceph/primary/\$name.keyring\n' '$FSID' '$MONH' > /etc/ceph/primary/ceph.conf
  rm -f /etc/ceph/primary/keyring
  cat > /etc/ceph/primary/client.b3export.keyring <<'EOK'
$KEY
EOK
  python3 /root/b3-rados-checkpoint.py init >/dev/null 2>&1 || true"
log "client.b3export reads: $*"
