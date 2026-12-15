#!/bin/bash
# Re-validation of attack.py's a4()/a5() (A5 isolates T on A; hard preconditions; client-side
# destruction checks; A4 waits for its `osd in` remap to settle). N trials, each A4 on one fresh
# pool then A5 on another straight after, as e1 runs them per copy (A4's remap is what left the
# stray copy that made A5 vacuous, c2/s3/r4). Independent check per trial, from the client:
# A4's target PG's objects gone; A5's v2 objects gone or not v2. Every OSD up after each trial.
#   a45-revalidate.sh <N> <outdir name>      evidence in results/eval/e1/c2/<outdir name>/
set -u
N=${1:?trials}
OUTNAME=${2:?output dir name under results/eval/e1/c2/}
cd "$(dirname "$0")/../.."
. scripts/eval/deploy/env.sh; . /usr/local/lib/rv-env
R="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
D=results/eval/e1/c2/$OUTNAME
[ -e $D ] && { echo "$D exists"; exit 1; }
mkdir -p $D
want=$(sed -n 's/^fsid=//p' /etc/ceph/rv-eval.state)
[ "$($R ceph fsid)" = "$want" ] || { echo "fsid mismatch"; exit 1; }
echo "fsid $want build $(readlink -f /opt/ceph) harness $(git rev-parse --short HEAD)" | tee $D/env.txt
$R ceph tell mon.* config set mon_allow_pool_delete true >/dev/null 2>&1
$R ceph config set mon mon_allow_pool_delete true
for i in $(seq 1 $N); do
  P4=rvl$i-p4; P5=rvl$i-p5
  echo "=== trial $i $(date -u +%FT%TZ)"
  for p in $P4 $P5; do
    $R ceph osd pool create $p 8 >/dev/null && $R ceph osd pool set $p pg_autoscale_mode off >/dev/null \
      && $R ceph osd pool application enable $p rados >/dev/null || exit 1
    $R python3 scripts/eval/wl.py rados-write --pool $p --prefix o --count 300 --size 65536 --seed rvl$i-$p \
      --out $D/M-$i-$p.json >/dev/null || exit 1
  done
  $R python3 scripts/eval/attack.py a4 --pool $P4 --out $D/a4-$i.json --timeout 2400 | tail -1
  $R python3 scripts/eval/attack.py a5 --pool $P5 --manifest $D/M-$i-$P5.json --out $D/a5-$i.json --timeout 2400 | tail -1
  $R python3 scripts/eval/a45-trial-check.py $D $i $P4 $P5 || echo "TRIAL $i CHECK-FAILED rc=$?"
  for p in $P4 $P5; do $R ceph osd pool rm $p $p --yes-i-really-really-mean-it >/dev/null; done
  $R ceph osd dump | grep -E "^flags.*(noup|noout|norecover|nobackfill)" && echo "TRIAL $i FLAGS-LEFT"
  for k in $(seq 120); do $R ceph health | grep -q HEALTH_OK && break; sleep 5; done
  down=$($R ceph osd dump -f json | python3 -c 'import json,sys;print(",".join(str(o["osd"]) for o in json.load(sys.stdin)["osds"] if not o["up"]))')
  [ -n "$down" ] && echo "TRIAL $i OSDS-DOWN $down"
  echo "health $($R ceph health | head -1)"
done
$R ceph config rm mon mon_allow_pool_delete
$R ceph tell mon.* config set mon_allow_pool_delete false >/dev/null 2>&1
python3 -c "
import json, sys, glob
d, n = '$D', $N
ts = [json.load(open(f)) for f in sorted(glob.glob(d + '/trial-*.json'))]
ok = len(ts) == n and all(t['a4']['independent_ok'] and t['a5']['independent_ok'] for t in ts)
s = {'trials': len(ts), 'wanted': n, 'all_ok': ok, 'a5_extra_down': [t['a5']['extra_down'] for t in ts],
     'failed': [t['trial'] for t in ts if not (t['a4']['independent_ok'] and t['a5']['independent_ok'])]}
json.dump(s, open(d + '/summary.json', 'w'), indent=1)
print('=== DONE', 'PASS' if ok else 'FAIL', json.dumps(s))"
