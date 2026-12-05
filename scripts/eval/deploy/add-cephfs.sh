#!/usr/bin/env bash
# Add MDS daemons and one CephFS filesystem ("cephfs") to the primary or the second cluster.
# Run from node0. No orchestrator: pools and `ceph fs new` by hand, MDS as rv-ceph@mds.<host>.
#   add-cephfs.sh primary   [mds hosts=node2 node3]   active + standby; keys from node0
#   add-cephfs.sh secondary                            one MDS on node5, node5's own keyring
# The MDS keyring goes in its data dir, /var/lib/ceph/mds/ceph-<host>/keyring.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
WHICH=${1:?primary|secondary}; shift || true
CAPS="mon 'allow profile mds' osd 'allow rw tag cephfs *=*' mds 'allow' mgr 'allow profile mds'"
if [[ $WHICH == primary ]]; then
  HOSTS=("$@"); [[ ${#HOSTS[@]} -gt 0 ]] || HOSTS=(node2 node3)
  C="sudo /usr/local/bin/ceph"
  FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
  [[ $($C fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary"
  $C osd pool ls | grep -qx cephfs_metadata || $C osd pool create cephfs_metadata 16 >/dev/null
  $C osd pool ls | grep -qx cephfs_data || $C osd pool create cephfs_data 32 >/dev/null
  $C fs ls | grep -q "name: cephfs," || $C fs new cephfs cephfs_metadata cephfs_data
  for h in "${HOSTS[@]}"; do
    KEY=$(eval $C auth get-or-create mds.$h $CAPS)
    on $h "set -e
      install -d -o ceph -g ceph /var/lib/ceph/mds/ceph-$h
      umask 077; cat > /var/lib/ceph/mds/ceph-$h/keyring <<'EOK'
$KEY
EOK
      chown ceph:ceph /var/lib/ceph/mds/ceph-$h/keyring
      systemctl enable rv-ceph@mds.$h >/dev/null 2>&1; systemctl restart rv-ceph@mds.$h"
  done
  CHK="$C mds stat"
elif [[ $WHICH == secondary ]]; then
  H=$SECONDARY_HOST
  on $H "set -e; . /usr/local/lib/rv-env
    test -s /etc/ceph/rv-eval-secondary.state
    ceph osd pool ls | grep -qx cephfs_metadata || ceph osd pool create cephfs_metadata 8 >/dev/null
    ceph osd pool ls | grep -qx cephfs_data || ceph osd pool create cephfs_data 16 >/dev/null
    ceph fs ls | grep -q 'name: cephfs,' || ceph fs new cephfs cephfs_metadata cephfs_data
    install -d -o ceph -g ceph /var/lib/ceph/mds/ceph-$H
    ceph auth get-or-create mds.$H $CAPS -o /var/lib/ceph/mds/ceph-$H/keyring
    chown ceph:ceph /var/lib/ceph/mds/ceph-$H/keyring; chmod 600 /var/lib/ceph/mds/ceph-$H/keyring
    systemctl enable rv-ceph@mds.$H >/dev/null 2>&1; systemctl restart rv-ceph@mds.$H"
  CHK="ssh -n root@$H '. /usr/local/lib/rv-env; ceph mds stat'"
else
  die "usage: add-cephfs.sh primary [hosts...] | secondary"
fi
for i in $(seq 1 60); do
  if eval "$CHK" 2>/dev/null | grep -q "up:active"; then log "cephfs active on the $WHICH cluster"; eval "$CHK"; exit 0; fi
  read -t 2 < <(tail -f /dev/null) || true
done
die "no active MDS after 120 s"
