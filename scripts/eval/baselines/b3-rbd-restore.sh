#!/usr/bin/env bash
# B3 for RBD: restore a node5 checkpoint into a new image on the primary. Run from node0, by
# the defender (node5's admin exports; the primary's admin imports).
#   b3-rbd-restore.sh <pool>/<image> <checkpoint snap|latest> <dest pool>/<dest image>
# The checkpoint is a snapshot of node5:b3hist/<pool>.<image> (b3-rbd-checkpoint.py). The
# stream goes node5 -> node0 -> primary; nothing is staged on disk. Prints one JSON line.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
SRC=${1:?pool/image}; SNAP=${2:?snap|latest}; DST=${3:?pool/image}
H=$SECONDARY_HOST; HIST="b3hist/${SRC%/*}.${SRC#*/}"
if [[ $SNAP == latest ]]; then
  SNAP=$(on $H ". /usr/local/lib/rv-env; rbd snap ls $HIST --format json" | python3 -c 'import json,sys; print(sorted(json.load(sys.stdin), key=lambda s: s["id"])[-1]["name"])')
fi
sudo /usr/local/bin/rbd info "$DST" >/dev/null 2>&1 && die "$DST exists"
t0=$(date +%s.%N)
ssh -o BatchMode=yes root@$H ". /usr/local/lib/rv-env; rbd export --no-progress $HIST@$SNAP -" | sudo /usr/local/bin/rbd import --no-progress - "$DST"
t1=$(date +%s.%N)
python3 -c "import json; print(json.dumps({'source': '$SRC', 'checkpoint': '$HIST@$SNAP', 'source_time': int('$SNAP'.split('-')[-1]), 'restored_to': '$DST', 'restore_seconds': $t1 - $t0}))"
