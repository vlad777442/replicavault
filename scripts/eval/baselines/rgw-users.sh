#!/usr/bin/env bash
# S3 users on the primary's RGW (node4), made with the primary's admin keyring on node0:
#   wl        owns the workload buckets (what an application would use)
#   b3reader  read-only identity that node5 pulls with (B3). It gets read access per bucket
#             through a bucket policy set by the owner (wl.py rgw-write --grant-read b3reader);
#             it owns nothing and cannot write or delete on the primary.
# Keys go to node0:/etc/ceph/rv-s3.json (root 0600), used by wl.py; b3-rgw-setup.sh hands
# b3reader's keys (only those) to node5.
#   rgw-users.sh [endpoint=http://10.10.1.5:7480]
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
EP=${1:-http://${IP[node4]}:7480}
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $(sudo /usr/local/bin/ceph fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary"
. /usr/local/lib/rv-env
getu() {  # create or fetch, print {"access_key","secret_key"}
  local u=$1 j
  j=$(sudo -E env PATH=$PATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH radosgw-admin user info --uid "$u" 2>/dev/null) ||
    j=$(sudo -E env PATH=$PATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH radosgw-admin user create --uid "$u" --display-name "$u")
  python3 -c 'import json,sys; k=json.load(sys.stdin)["keys"][0]; print(json.dumps({"access_key":k["access_key"],"secret_key":k["secret_key"]}))' <<<"$j"
}
WL=$(getu wl); RD=$(getu b3reader)
sudo install -m 600 -o root -g root /dev/null /etc/ceph/rv-s3.json
python3 -c "import json,sys; print(json.dumps({'fsid':'$FSID','endpoint':'$EP','users':{'wl':$WL,'b3reader':$RD}},indent=1))" |
  sudo tee /etc/ceph/rv-s3.json >/dev/null
log "users wl and b3reader on the primary's RGW ($EP); keys in /etc/ceph/rv-s3.json"
