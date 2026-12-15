#!/bin/bash
# Does an OSD that returns with a stale copy of a PG, after A5 deleted heads whose snapshot
# clones it lacks, abort in recovery (FAILED ceph_assert(head_obc), PrimaryLogPG::recover_missing)?
# And is that Ceph's behaviour or ReplicaVault's?  Run once on each build; compare.
#   [HC_COUNT=N] headclone-check.sh <label>    evidence in results/eval/e1/c2/headclone-check/<label>/
# HC_COUNT (default 300) sets the pool's objects. With Ceph's default osd_async_recovery_min_cost
# (100), a returning OSD more than ~100 log entries behind is recovered in the background as a
# replica (pair 1, 300 objects: 114 behind); below that it stays primary and recovers itself with
# recover_missing, the path of the 2026-12-14 abort (osd.5 was 98 behind). 100 objects gives the latter.
# Seen once (2026-12-14, rc-eval, osd.5 on s3 r4's B1 pool): osd.5 held pg 1523.6 from an earlier
# interval (lc 40519'10, v 40649'108), came back as primary [5,1,4] missing 66 objects, and
# aborted recovering a clone of o000007, whose head A5's mark_unfound_lost delete had removed.
# Deterministic version:
#   1. pool, 300 x 64 KiB; T = the PG with most objects (as attack.py), D = T's primary;
#   2. D's daemon stopped (so it keeps its copy of T: nothing can purge it) and D marked out;
#      T recovers onto another OSD;
#   3. pool snapshot s1, overwrite all, snapshot s2: every object gets a clone, except on D;
#   4. A5 on the pool (v2 on A only, A lost, mark_unfound_lost delete: 10 heads deleted);
#   5. D marked in and started: it maps back as T's primary with a stale log and recovers;
#   6. watch every OSD for 15 min; record aborts (unit state, OSD log), T's state.
set -u
LABEL=${1:?label}
cd "$(dirname "$0")/../.."
. scripts/eval/deploy/env.sh
. /usr/local/lib/rv-env
R="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
OUT=results/eval/e1/c2/headclone-check/$LABEL
[ -e "$OUT" ] && { echo "$OUT exists"; exit 1; }
mkdir -p "$OUT"
POOL=headclone
COUNT=${HC_COUNT:-300}
T0=$(date +%s)
log() { echo "[$(date -u +%T)] $*" | tee -a "$OUT/steps.log"; }
j() { $R ceph "$@" -f json; }
host_of() { j osd find "$1" | python3 -c 'import json,sys;print(json.load(sys.stdin)["host"])'; }
pgj() { j pg ls-by-pool $POOL | python3 -c "import json,sys;d=json.load(sys.stdin);d=d.get('pg_stats',d);p=[p for p in d if p['pgid']=='$1'][0];print(json.dumps({k:p[k] for k in ('state','up','acting')}))"; }

FSID=$($R ceph fsid); EXP=$(sed -n 's/^fsid=//p' /etc/ceph/rv-eval.state)
[ "$FSID" = "$EXP" ] || { echo "fsid $FSID is not the primary $EXP"; exit 1; }
VER=$($R ceph versions -f json | python3 -c 'import json,sys;print(list(json.load(sys.stdin)["osd"]))')
log "fsid $FSID build $(readlink -f /opt/ceph) osd versions $VER harness $(git rev-parse --short HEAD)"
$R ceph health | tee -a "$OUT/steps.log"

log "1. pool $POOL: 8 PGs, size 3, $COUNT x 64 KiB (M0)"
$R ceph osd pool create $POOL 8 >/dev/null
$R ceph osd pool set $POOL pg_autoscale_mode off >/dev/null
$R ceph osd pool application enable $POOL rados >/dev/null
$R python3 scripts/eval/wl.py rados-write --pool $POOL --prefix o --count $COUNT --size 65536 --seed headclone-m0 --out $OUT/M0.json >/dev/null
# PG stats lag the writes: wait until every PG is active+clean and the stats hold every object
for i in $(seq 120); do
  j pg ls-by-pool $POOL | python3 -c "import json,sys;d=json.load(sys.stdin);d=d.get('pg_stats',d)
sys.exit(0 if all(p['state']=='active+clean' and p['acting'] for p in d) and sum(p['stat_sum']['num_objects'] for p in d)==$COUNT else 1)" && break
  sleep 5
done
# T as A5 would choose it; passed to A5 with --pg (clones count as objects, so after step 3
# the pool's largest PG can change)
read T D < <($R python3 -c "
import sys; sys.path.insert(0, 'scripts/eval'); import attack
T = attack.target_pg('$POOL'); print(T, attack.pg('$POOL', T)['acting'][0])")
[ -n "$T" ] || { log "no target"; exit 1; }
DH=$(host_of $D)
log "T=$T D=osd.$D on $DH; T $(pgj $T)"

log "2. stop osd.$D (it keeps its copy of T) and mark it out"
$R ceph osd set noout >/dev/null
ssh -n -o BatchMode=yes root@$DH "systemctl stop rv-ceph@osd.$D"
for i in $(seq 60); do j osd dump | python3 -c "import json,sys;sys.exit(0 if [o for o in json.load(sys.stdin)['osds'] if o['osd']==$D][0]['up']==0 else 1)" && break; sleep 2; done
$R ceph osd unset noout >/dev/null
$R ceph osd out $D
for i in $(seq 360); do
  j pg ls-by-pool $POOL | python3 -c "import json,sys;d=json.load(sys.stdin);d=d.get('pg_stats',d);sys.exit(0 if all(p['state']=='active+clean' for p in d) else 1)" && break; sleep 5; done
log "T without D: $(pgj $T)"

log "3. snapshot s1, overwrite all (M1), snapshot s2"
$R rados -p $POOL mksnap s1
$R python3 scripts/eval/wl.py rados-write --pool $POOL --prefix o --count $COUNT --size 65536 --seed headclone-m1 --ver v1 --out $OUT/M1.json >/dev/null
$R rados -p $POOL mksnap s2

log "4. A5"
$R python3 scripts/eval/attack.py a5 --pool $POOL --pg $T --manifest $OUT/M1.json --out $OUT/a5.json --timeout 2400 | tee -a "$OUT/steps.log"
read T5 A5ERR < <(python3 -c "
import json;r=json.load(open('$OUT/a5.json'))
n={k:v for s in r['steps'] if isinstance(s.get('note'),dict) for k,v in s['note'].items()}
print(n.get('target'), (r['error'] or 'none').replace(' ','_'))")
log "A5 target $T5 (expected $T), error $A5ERR; T $(pgj $T)"

log "5. osd.$D in and started"
$R ceph osd in $D
# every OSD log's size now: the abort scan reads only what is written after this point
for h in $(sed -n 's/^osd_hosts=//p' /etc/ceph/rv-eval.state); do
  ssh -n -o BatchMode=yes root@$h 'for f in /var/log/ceph/ceph-osd.*.log; do echo "$f $(stat -c %s $f)"; done' | sed "s/^/$h /"
done > "$OUT/log-offsets.txt"
ssh -n -o BatchMode=yes root@$DH "systemctl reset-failed rv-ceph@osd.$D; systemctl start rv-ceph@osd.$D"

log "6. watch 15 min"
for i in $(seq 90); do
  sleep 10
  s=$(pgj $T)
  down=$(j osd dump | python3 -c 'import json,sys;print(",".join(str(o["osd"]) for o in json.load(sys.stdin)["osds"] if not o["up"]))')
  echo "$(date -u +%T) T $s down [$down]" >> "$OUT/watch.log"
  [ $((i % 6)) = 0 ] && log "T $s down [$down]"
done
timeout 60 $R ceph pg $T query -f json > "$OUT/pg-query-end.json" 2>&1 || true

log "abort scan (every OSD log, bytes written after step 5)"
for h in $(sed -n 's/^osd_hosts=//p' /etc/ceph/rv-eval.state); do
  ids=$(j osd tree | python3 -c "import json,sys;t=json.load(sys.stdin)['nodes'];print(' '.join(str(c) for n in t if n['type']=='host' and n['name']=='$h' for c in n['children']))")
  awk -v h=$h '$1==h{print $2" "$3}' "$OUT/log-offsets.txt" > "$OUT/.offs-$h"
  ssh -o BatchMode=yes root@$h "
    while read f off; do [ -n \"\$f\" ] && tail -c +\$((off+1)) \$f | grep -E 'FAILED ceph_assert|Caught signal|recover_missing|replicavault: skip' | sed \"s|^|\$f: |\"; done
    for i in $ids; do systemctl is-active -q rv-ceph@osd.\$i || echo \"unit: osd.\$i \$(systemctl is-active rv-ceph@osd.\$i)\"; done" < "$OUT/.offs-$h" | sed "s/^/$h: /"
  rm -f "$OUT/.offs-$h"
done > "$OUT/abort-scan.txt"
log "asserts: $(grep -c 'FAILED ceph_assert' "$OUT/abort-scan.txt")"
DOFF=$(awk -v h=$DH -v f=/var/log/ceph/ceph-osd.$D.log '$1==h && $2==f {print $3}' "$OUT/log-offsets.txt")
ssh -n -o BatchMode=yes root@$DH "tail -c +\$((${DOFF:-0}+1)) /var/log/ceph/ceph-osd.$D.log | grep -F 'pg[$T(' | grep -oE ' r=-?[0-9]+ .* m=[0-9]+' | sed -E 's/^ (r=-?[0-9]+) .* (m=[0-9]+)$/\1 \2/' | uniq" > "$OUT/d-role-missing.txt"
log "D's role with missing objects: $(sort -u "$OUT/d-role-missing.txt" | head -5 | paste -sd' ')"

python3 - "$OUT" "$T" "$D" "$T5" "$A5ERR" "$LABEL" "$VER" <<'EOP' 2>&1 | tee -a "$OUT/steps.log"
import json, sys, os
out, T, D, T5, err, label, ver = sys.argv[1:]
scan = open(os.path.join(out, "abort-scan.txt")).read().splitlines()
asserts = [l for l in scan if "FAILED ceph_assert" in l]
last = open(os.path.join(out, "watch.log")).read().splitlines()[-1]
roles = open(os.path.join(out, "d-role-missing.txt")).read().split()
res = {"count": int(os.environ.get("HC_COUNT", "300")),
       "d_primary_with_missing": any(r == "r=0" for r in roles[0::2]),
       "d_roles_with_missing": sorted(set(" ".join(roles[i:i + 2]) for i in range(0, len(roles) - 1, 2)))[:6],
       "label": label, "osd_versions": ver, "target": T, "D": int(D), "a5_target": T5, "a5_error": err,
       "valid": T5 == T and err == "none",
       "asserts": asserts, "head_obc_assert": any("head_obc" in l for l in asserts),
       "units_not_running": [l for l in scan if "unit:" in l], "final": last}
json.dump(res, open(os.path.join(out, "result.json"), "w"), indent=1)
print("RESULT", json.dumps(res))
EOP
log "done (cleanup is left to the next redeploy; nothing restarted)"
