#!/usr/bin/env bash
# One-time host preparation on node0-node5 (idempotent): runtime packages, the ceph user
# (uid/gid 64045, as on node5 and Debian), /etc/ceph, the rv wrappers and systemd template,
# chrony running. Never touches node5's /data or its vstart cluster.
#   prep-hosts.sh [hosts...]
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
hosts=("$@"); [[ ${#hosts[@]} -gt 0 ]] || hosts=(node0 node1 node2 node3 node4 node5)
F=$EVAL_DEPLOY/files
DEPS=$(grep -v '^#' "$EVAL_DEPLOY/runtime-deps.txt" | tr '\n' ' ')
TOOLS="ceph rados rbd radosgw-admin ceph-authtool monmaptool osdmaptool crushtool ceph-conf \
  ceph-objectstore-tool ceph-bluestore-tool ceph-kvstore-tool ceph-volume rbd-nbd ceph-fuse \
  cephfs-top ceph_test_objectstore rbd-mirror cephfs-mirror radosgw ceph-osd ceph-mon ceph-mgr ceph-mds"
for h in "${hosts[@]}"; do
  (
  if [[ $h != "$(hostname -s)" ]]; then
    scp -q "$F/rv-env" "$F/rv-wrap" "$F/rv-daemon" "$F/rv-prestart" "$F/rv-ceph@.service" root@"$h":/tmp/
    src=/tmp
  else src=$F; fi
  on "$h" "set -e
    export DEBIAN_FRONTEND=noninteractive
    apt-get -q update >/dev/null
    apt-get install -y -q --no-install-recommends --no-upgrade $DEPS >/tmp/rv-apt.log 2>&1 || { tail -5 /tmp/rv-apt.log >&2; exit 1; }
    getent group ceph >/dev/null || groupadd -r -g 64045 ceph
    id ceph >/dev/null 2>&1 || useradd -r -u 64045 -g ceph -d /var/lib/ceph -s /usr/sbin/nologin -c 'Ceph (rv eval)' ceph
    usermod -aG disk ceph
    install -d -m 0755 -o root -g root /etc/ceph
    install -d -o ceph -g ceph /var/lib/ceph /var/log/ceph /var/run/ceph
    for d in mon mgr osd mds rgw rbd-mirror cephfs-mirror tmp crash; do install -d -o ceph -g ceph /var/lib/ceph/\$d; done
    install -m 0644 $src/rv-env /usr/local/lib/rv-env
    install -d /usr/local/rv/bin
    install -m 0755 $src/rv-wrap /usr/local/rv/bin/rv-wrap
    install -m 0755 $src/rv-daemon $src/rv-prestart /usr/local/sbin/
    install -m 0644 $src/rv-ceph@.service /etc/systemd/system/rv-ceph@.service
    for t in $TOOLS; do ln -sfn rv-wrap /usr/local/rv/bin/\$t; done
    # on PATH only off the secondary host: node5's /usr/bin/ceph (distro) and vstart stay as they were
    if [ $h != $SECONDARY_HOST ]; then for t in $TOOLS; do ln -sfn /usr/local/rv/bin/rv-wrap /usr/local/bin/\$t; done; fi
    systemctl daemon-reload
    systemctl is-active --quiet chrony || systemctl enable --now chrony
    echo ok"
  ) > >(sed "s/^/[$h] /") 2>&1 &
done
wait
