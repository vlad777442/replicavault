#!/usr/bin/env bash
# Install B3's tools on node5 and start its scheduler. Run from node0. Idempotent.
#   - the checkpoint tools for RBD, RGW and raw RADOS, and the scheduler, into /root (0700)
#   - node5's rbd-mirror daemon (client.node5: profile rbd-mirror), made with node5's own
#     admin keyring, and the history pool b3hist
#   - b3-scheduler.service; its config /root/b3-schedule.json starts empty
# RGW's remotes come from b3-rgw-setup.sh; the raw-RADOS read key from b3-rados-setup.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
D=$(dirname "$(readlink -f "$0")")
H=$SECONDARY_HOST
scp -q "$D/b3-rbd-checkpoint.py" "$D/b3-rbd-snapcopy.py" "$D/b3-rgw-checkpoint.py" "$D/b3-rados-checkpoint.py" "$D/b3-rados-snapexport.py" "$D/b3-cephfs-checkpoint.py" "$D/b3-scheduler.py" root@$H:/root/
on $H "set -e
  . /usr/local/lib/rv-env
  test -s /etc/ceph/rv-eval-secondary.state
  chmod 700 /root/b3-*.py
  K=/etc/ceph/ceph.client.node5.keyring
  [ -s \$K ] || ceph auth get-or-create client.node5 mon 'profile rbd-mirror' osd 'profile rbd' -o \$K
  chown ceph:ceph \$K; chmod 600 \$K
  systemctl enable rv-ceph@rbd-mirror.node5 >/dev/null 2>&1; systemctl start rv-ceph@rbd-mirror.node5
  ceph osd pool ls | grep -qx b3hist || { ceph osd pool create b3hist 16 >/dev/null; ceph osd pool application enable b3hist rbd >/dev/null; }
  [ -s /root/b3-schedule.json ] || echo '{\"rbd\": [], \"rgw\": [], \"rados\": [], \"cephfs\": []}' > /root/b3-schedule.json
  cat > /etc/systemd/system/b3-scheduler.service <<'EOU'
[Unit]
Description=B3 checkpoint scheduler (second cluster)
After=network-online.target

[Service]
ExecStart=/bin/bash -c '. /usr/local/lib/rv-env; exec python3 -W ignore /root/b3-scheduler.py run'
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOU
  systemctl daemon-reload; systemctl enable b3-scheduler >/dev/null 2>&1; systemctl restart b3-scheduler
  systemctl is-active rv-ceph@rbd-mirror.node5 b3-scheduler"
log "B3 tools and scheduler installed on $H"
