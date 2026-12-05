#!/usr/bin/env bash
# Add one RGW (beast, plain HTTP) to the primary or the second cluster, as systemd unit
# rv-ceph@rgw.<host>. Run from node0.
#   add-rgw.sh primary   [host=node4] [port=7480]   key made with node0's admin keyring
#   add-rgw.sh secondary [port=7480]                 everything happens on node5, with node5's
#                                                     own admin keyring (it never leaves node5)
# The keyring goes in RGW's data dir, /var/lib/ceph/radosgw/ceph-rgw.<host>/keyring, where it
# looks by default. The primary's RGW runs on node4, the OSD host without a MON or MGR. Zone: the default one
# (realm, zonegroup and zone "default"), created by RGW on first start.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
WHICH=${1:?primary|secondary}
if [[ $WHICH == primary ]]; then
  H=${2:-node4}; PORT=${3:-7480}
  FSID=$(sudo cat $STATE | sed -n 's/^fsid=//p')
  [[ -n $FSID ]] || die "no primary state in $STATE"
  [[ $(sudo /usr/local/bin/ceph fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary $FSID"
  KEY=$(sudo /usr/local/bin/ceph auth get-or-create client.rgw.$H mon 'allow rw' osd 'allow rwx' mgr 'allow rw')
  sudo /usr/local/bin/ceph config set client.rgw.$H rgw_frontends "beast port=$PORT"
  on $H "set -e
    install -d -o ceph -g ceph /var/lib/ceph/radosgw/ceph-rgw.$H
    umask 077; cat > /var/lib/ceph/radosgw/ceph-rgw.$H/keyring <<'EOK'
$KEY
EOK
    chown ceph:ceph /var/lib/ceph/radosgw/ceph-rgw.$H/keyring
    systemctl enable rv-ceph@rgw.$H; systemctl restart rv-ceph@rgw.$H"
elif [[ $WHICH == secondary ]]; then
  H=$SECONDARY_HOST; PORT=${2:-7480}
  on $H "set -e
    . /usr/local/lib/rv-env
    test -s /etc/ceph/rv-eval-secondary.state
    install -d -o ceph -g ceph /var/lib/ceph/radosgw/ceph-rgw.$H
    K=/var/lib/ceph/radosgw/ceph-rgw.$H/keyring
    ceph auth get-or-create client.rgw.$H mon 'allow rw' osd 'allow rwx' mgr 'allow rw' -o \$K
    chown ceph:ceph \$K; chmod 600 \$K
    ceph config set client.rgw.$H rgw_frontends 'beast port=$PORT'
    systemctl enable rv-ceph@rgw.$H; systemctl restart rv-ceph@rgw.$H"
else
  die "usage: add-rgw.sh primary [host] [port] | secondary [port]"
fi
IPH=${IP[$H]}
for i in $(seq 1 60); do
  if curl -s -o /dev/null -w '%{http_code}' http://$IPH:$PORT/ | grep -q 200; then
    log "RGW on $H answers at http://$IPH:$PORT"; exit 0
  fi
  sleep 2
done
die "RGW on $H did not answer on port $PORT within 120 s (see /var/log/ceph on $H)"
