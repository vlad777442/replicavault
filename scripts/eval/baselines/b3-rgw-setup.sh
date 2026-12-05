#!/usr/bin/env bash
# B3 for RGW: set up node5's side of the pull. Run from node0 after add-rgw.sh (both clusters)
# and rgw-users.sh.
#   b3-rgw-setup.sh            node5's user b3vault, rclone remotes, the checkpoint tool
#   b3-rgw-setup.sh <bucket> [lock-days=7]   also the locked vault bucket b3-<bucket>
# node5 receives only b3reader's keys (read-only on the primary). b3vault is created on node5
# with node5's own admin keyring; its keys stay on node5.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
H=$SECONDARY_HOST
RD=$(sudo python3 -c 'import json; u=json.load(open("/etc/ceph/rv-s3.json"))["users"]["b3reader"]; print(u["access_key"], u["secret_key"])')
EP=$(sudo python3 -c 'import json; print(json.load(open("/etc/ceph/rv-s3.json"))["endpoint"])')
read -r RAK RSK <<<"$RD"
scp -q "$(dirname "$(readlink -f "$0")")/b3-rgw-checkpoint.py" root@$H:/root/b3-rgw-checkpoint.py
on $H "set -e
  . /usr/local/lib/rv-env
  test -s /etc/ceph/rv-eval-secondary.state
  j=\$(radosgw-admin user info --uid b3vault 2>/dev/null || radosgw-admin user create --uid b3vault --display-name b3vault)
  read -r VAK VSK < <(python3 -c 'import json,sys; k=json.load(sys.stdin)[\"keys\"][0]; print(k[\"access_key\"], k[\"secret_key\"])' <<<\"\$j\")
  install -d -m 700 /root/.config/rclone
  umask 077
  cat > /root/.config/rclone/rclone.conf <<EOC
[prim]
type = s3
provider = Ceph
access_key_id = $RAK
secret_access_key = $RSK
endpoint = $EP

[vault]
type = s3
provider = Ceph
access_key_id = \$VAK
secret_access_key = \$VSK
endpoint = http://${IP[$H]}:7480
EOC
  chmod 700 /root/b3-rgw-checkpoint.py"
log "node5: rclone remotes prim (b3reader @ $EP) and vault (b3vault @ node5)"
if [[ $# -ge 1 ]]; then
  on $H "python3 /root/b3-rgw-checkpoint.py init $1 --lock-days ${2:-7}"
fi
