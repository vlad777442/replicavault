#!/usr/bin/env bash
# B5 verification (CLAUDE.md Phase 2 step 2: it protects what it claims, before any attack).
# On a config A5 cluster (create-cluster.sh A5 vanilla):
#   1. pool b5v: 200 objects of 64 KiB, manifest M0
#   2. under a background write load (rados bench on b5load), one frozen snapshot per host
#      (rv-b5 snap v1, all four hosts at once); the freeze times are recorded
#   3. every b5v object is deleted (an operator's mistake)
#   4. b5-restore.py from v1: deep fsck of each snapshot copy, every object read back and
#      compared with M0
#   b5-verify.sh <outdir>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
. /usr/local/lib/rv-env
OUT=${1:?outdir}; mkdir -p "$OUT"; OUT=$(readlink -f "$OUT")
E="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "not the primary"
[[ $(sudo sed -n 's/^config=//p' $STATE) == A5 ]] || die "needs config A5"
for p in b5v b5load; do $C osd pool create $p 32 >/dev/null; $C osd pool application enable $p rados >/dev/null; done
$E python3 $RV_REPO/scripts/eval/wl.py rados-write --pool b5v --count 200 --size 65536 --out $OUT/m0.json
sudo chmod a+r $OUT/m0.json
sudo /usr/local/bin/rados bench -p b5load 60 write -t 16 --no-cleanup > $OUT/load.txt 2>&1 &
LP=$!
read -t 15 < <(tail -f /dev/null) || true
log "snapshot v1 on every host, under load"
pids=()
for h in "${OSD_HOSTS[@]}"; do on $h "rv-b5 snap v1" > $OUT/snap-$h.json & pids+=($!); done
for p in "${pids[@]}"; do wait $p; done
cat $OUT/snap-*.json
wait $LP || true
grep -E "Bandwidth|Average Latency|Max latency" $OUT/load.txt || true
log "delete every b5v object"
$E python3 - $OUT <<'EOP'
import json, sys, rados
c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
io = c.open_ioctx("b5v")
for n in json.load(open(sys.argv[1] + "/m0.json"))["items"]:
    io.remove_object(n)
print("deleted; objects left:", sum(1 for _ in io.list_objects()))
EOP
log "restore from v1"
$E python3 $RV_REPO/scripts/eval/baselines/b5-restore.py --tag v1 --pool b5v --manifest $OUT/m0.json --all-osds --out $OUT/restore.json | tee $OUT/summary.txt
python3 -c "
import json; r=json.load(open('$OUT/restore.json'))
for o, x in sorted(r['per_osd'].items(), key=lambda k: int(k[0])):
    print('osd.%s %s fsck_rc=%s listed=%s %s' % (o, x.get('host'), x.get('fsck_rc'), x.get('listed'), (x.get('fsck') or x.get('error') or '').strip().splitlines()[-1:] ))
" | tee -a $OUT/summary.txt
