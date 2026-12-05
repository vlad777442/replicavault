#!/usr/bin/env bash
# B3 for RBD: snapshot-based rbd-mirror from the primary to node5, one-way. Run from node0
# after b3-install.sh.
#   b3-rbd-setup.sh pool  <pool>
#       Mirror mode "image" on both sides; peer bootstrap created on the primary, imported on
#       node5 with --direction rx-only, so the primary keeps no credential for node5
#       (b3-verification.md, V3). The token passes through node0 once and is not kept.
#   b3-rbd-setup.sh image <pool>/<image> <interval>    e.g. 15m, 1h, 1d
#       Enable snapshot mirroring of the image, add the primary's mirror-snapshot schedule,
#       and register the image with node5's scheduler at the same interval.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
H=$SECONDARY_HOST
R="sudo /usr/local/bin/rbd"; C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary"
case ${1:-} in
pool)
  P=${2:?pool}
  $R mirror pool info "$P" | grep -q "^Mode: image" || $R mirror pool enable "$P" image
  TOK=$($R mirror pool peer bootstrap create --site-name primary "$P")
  on $H "set -e; . /usr/local/lib/rv-env
    ceph osd pool ls | grep -qx '$P' || { ceph osd pool create '$P' 16 >/dev/null; ceph osd pool application enable '$P' rbd >/dev/null; }
    rbd mirror pool enable '$P' image
    T=\$(mktemp); trap 'rm -f \$T' EXIT; echo '$TOK' > \$T
    rbd mirror pool info '$P' | grep -q 'Peer Sites: none' && rbd mirror pool peer bootstrap import --site-name secondary --direction rx-only '$P' \$T
    rbd mirror pool info '$P'"
  log "pool $P mirrored to $H (rx-only on $H)"
  ;;
image)
  SPEC=${2:?pool/image}; IV=${3:?interval}; P=${SPEC%/*}; I=${SPEC#*/}
  case $IV in *m) S=$(( ${IV%m} * 60 ));; *h) S=$(( ${IV%h} * 3600 ));; *d) S=$(( ${IV%d} * 86400 ));; *) die "interval like 15m, 1h, 1d";; esac
  $R mirror image enable "$SPEC" snapshot
  $R mirror snapshot schedule add --pool "$P" --image "$I" "$IV"
  $R mirror snapshot schedule ls --pool "$P" --image "$I"
  on $H "python3 - <<'EOF'
import json
p='/root/b3-schedule.json'; c=json.load(open(p))
c['rbd']=[t for t in c.get('rbd',[]) if t['image']!='$SPEC']+[{'image':'$SPEC','interval':$S}]
json.dump(c,open(p,'w'),indent=1)
EOF"
  log "$SPEC: snapshot mirroring every $IV; node5 checkpoints each completed sync"
  ;;
*) die "usage: b3-rbd-setup.sh pool <pool> | image <pool>/<image> <interval>" ;;
esac
