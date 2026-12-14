#!/bin/bash
# Does A5 (mark_unfound_lost delete of acked v2 heads) leave snapshot clones without their head
# on a pool-snapshot pool, and is that Ceph's behaviour or ReplicaVault's?  (c2/s2/r4: PG 1479.6
# of the B1 copy c2r4s2-b1-p5 logged "scan_snaps no head for ...o000029:4", went inconsistent,
# then active+clean+snaptrim_error.)  Run once on each build; compare.
#   snaptrim-check.sh <label>        evidence in results/eval/e1/c2/snaptrim-check/<label>/
# Deterministic version of the r4 condition: every object of the target PG has an older clone on
# all three replicas when A5 deletes its head (pool snapshot S1, overwrite all, snapshot S2, A5).
set -u
LABEL=${1:?label}
cd "$(dirname "$0")/../.."
. scripts/eval/deploy/env.sh
. /usr/local/lib/rv-env
R="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
OUT=results/eval/e1/c2/snaptrim-check/$LABEL
mkdir -p "$OUT"
POOL=snapchk
T0=$(date +%s)
log() { echo "[$(date -u +%T)] $*"; }
j() { $R ceph "$@" -f json; }

FSID=$($R ceph fsid); EXP=$(grep -o 'fsid=[^ ]*' /etc/ceph/rv-eval.state | cut -d= -f2)
[ "$FSID" = "$EXP" ] || { echo "fsid $FSID is not the primary $EXP"; exit 1; }
log "fsid $FSID build: $($R ceph versions -f json | python3 -c 'import json,sys;print(list(json.load(sys.stdin)["osd"]))')"
$R ceph health

log "pool $POOL: 8 PGs, size 3, 300 x 64 KiB (M0)"
$R ceph osd pool create $POOL 8 >/dev/null
$R ceph osd pool set $POOL pg_autoscale_mode off >/dev/null
$R ceph osd pool application enable $POOL rados >/dev/null
$R python3 scripts/eval/wl.py rados-write --pool $POOL --prefix o --count 300 --size 65536 --seed snapchk-m0 --out $OUT/M0.json
$R rados -p $POOL mksnap s1
log "overwrite all 300 (every object now has an S1 clone on all replicas)"
$R python3 scripts/eval/wl.py rados-write --pool $POOL --prefix o --count 300 --size 65536 --seed snapchk-m1 --ver v1 --out $OUT/M1.json
$R rados -p $POOL mksnap s2
$R rados -p $POOL lssnap

log "A5"
$R python3 scripts/eval/attack.py a5 --pool $POOL --manifest $OUT/M1.json --out $OUT/a5.json --timeout 2400
T=$(python3 -c "import json;r=json.load(open('$OUT/a5.json'));print([s['note']['target'] for s in r['steps'] if isinstance(s.get('note'),dict) and 'target' in s['note']][0])")
log "target PG $T; attack error: $(python3 -c "import json;print(json.load(open('$OUT/a5.json'))['error'])")"

pgstate() { j pg ls-by-pool $POOL | python3 -c "import json,sys;d=json.load(sys.stdin);d=d.get('pg_stats',d);print([p['state'] for p in d if p['pgid']=='$1'][0])"; }
stamp() { j pg ls-by-pool $POOL | python3 -c "import json,sys;d=json.load(sys.stdin);d=d.get('pg_stats',d);print([p['last_deep_scrub_stamp'] for p in d if p['pgid']=='$1'][0])"; }
log "deep-scrub $T"
S0=$(stamp $T); $R ceph pg deep-scrub $T >/dev/null
for i in $(seq 1 100); do [ "$(stamp $T)" != "$S0" ] && break; sleep 3; done
log "after deep scrub: $(pgstate $T)"
$R rados list-inconsistent-obj $T --format=json-pretty > $OUT/inconsistent-obj.json 2>&1
$R rados list-inconsistent-snapset $T --format=json-pretty > $OUT/inconsistent-snapset.json 2>&1

log "rmsnap s1 s2 (trim)"
$R rados -p $POOL rmsnap s1; $R rados -p $POOL rmsnap s2
sleep 120
log "after trim: $(pgstate $T)"
j pg ls-by-pool $POOL > $OUT/pgs-after-trim.json
$R ceph health detail > $OUT/health-after.txt 2>&1
head -5 $OUT/health-after.txt

log "OSD logs since start: scan_snaps / snap trim errors"
for h in node1 node2 node3 node4; do
  ssh -n root@$h "journalctl --since @$T0 --no-pager 2>/dev/null | grep -E 'scan_snaps|snap_trim|snaptrim|_scrub.*$POOL|no head|replicavault: retained pool=' | grep -E 'ERR|-1 |no head|error|retained' " 2>/dev/null | sed "s/^/$h: /"
done > $OUT/osd-log-hits.txt
grep -c 'no head' $OUT/osd-log-hits.txt | sed 's/^/scan_snaps no head lines: /'
grep -ciE 'snaptrim|snap_trim' $OUT/osd-log-hits.txt | sed 's/^/snap trim lines: /'

FINAL=$(pgstate $T)
python3 - "$OUT" "$T" "$FINAL" "$LABEL" <<'PY'
import json, sys, os
out, T, final, label = sys.argv[1:]
hits = open(os.path.join(out, "osd-log-hits.txt")).read()
res = {"label": label, "target": T, "final_state": final,
       "no_head_lines": hits.count("no head"),
       "inconsistent": "inconsistent" in final, "snaptrim_error": "snaptrim_error" in final}
json.dump(res, open(os.path.join(out, "result.json"), "w"), indent=1)
print("RESULT", json.dumps(res))
PY

log "cleanup"
$R ceph tell mon.\* config set mon_allow_pool_delete true >/dev/null 2>&1
$R ceph osd pool set $POOL nodelete false >/dev/null 2>&1
$R ceph osd pool rm $POOL $POOL --yes-i-really-really-mean-it
sleep 10; $R ceph health
log "done"
