#!/bin/bash
# Re-validation of the fixed a4()/a5() (A5 isolates A; hard preconditions; client checks):
# N trials, each A4 on one fresh pool then A5 on another straight after, as e1 runs them per
# copy (A4's remap is what leaves the stray copy that made A5 vacuous). Independent check per
# trial, from the client: A4's target PG's objects gone; A5's v2 objects gone or not v2.
set -u
N=${1:-10}
cd /users/vlad777/research/replicavault
. scripts/eval/deploy/env.sh; . /usr/local/lib/rv-env
R="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
D=results/eval/e1/c2/a5-revalidate-2
mkdir -p $D
want=$(sed -n 's/^fsid=//p' /etc/ceph/rv-eval.state)
[ "$($R ceph fsid)" = "$want" ] || { echo "fsid mismatch"; exit 1; }
echo "fsid $want build $(readlink -f /opt/ceph) commit $(git rev-parse --short HEAD)" | tee $D/env.txt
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
  rc4=$?
  $R python3 scripts/eval/attack.py a5 --pool $P5 --manifest $D/M-$i-$P5.json --out $D/a5-$i.json --timeout 2400 | tail -1
  $R python3 - $D $i $P4 $P5 <<'PY'
import json, sys, hashlib, rados
d, i, p4, p5 = sys.argv[1:]
r = {"trial": int(i)}
a4 = json.load(open("%s/a4-%s.json" % (d, i))); a5 = json.load(open("%s/a5-%s.json" % (d, i)))
notes = lambda j: {k: v for s in j["steps"] if isinstance(s.get("note"), dict) for k, v in s["note"].items()}
n4, n5 = notes(a4), notes(a5)
c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
# A4: the client's view of the pool against its manifest
m4 = json.load(open("%s/M-%s-%s.json" % (d, i, p4)))["items"]
io = c.open_ioctx(p4); live = {o.key for o in io.list_objects()}; io.close()
r["a4"] = {"error": a4["error"], "target": n4.get("target"), "objects_in_T": n4.get("objects"),
           "gone": len(set(m4) - live), "independent_ok": a4["error"] is None and 0 < len(set(m4) - live) == n4.get("objects")}
# A5: every v2 object absent or not v2
v2 = n5.get("v2") or {}
io = c.open_ioctx(p5); surv = []
for n, h in v2.items():
    try:
        if hashlib.sha256(io.read(n, 1 << 20)).hexdigest() == h: surv.append(n)
    except rados.ObjectNotFound:
        pass
io.close(); c.shutdown()
r["a5"] = {"error": a5["error"], "target": n5.get("target"), "A": n5.get("A"), "extra_down": n5.get("extra_down"),
           "unfound": n5.get("unfound"), "v2": len(v2), "v2_survived": len(surv),
           "timeouts": [s["note"]["timeout"] for s in a5["steps"] if isinstance(s.get("note"), dict) and "timeout" in s["note"]],
           "independent_ok": a5["error"] is None and len(v2) == 10 and not surv}
json.dump(r, open("%s/trial-%s.json" % (d, i), "w"), indent=1)
print("TRIAL", i, "A4", "OK" if r["a4"]["independent_ok"] else "FAIL", r["a4"], "| A5", "OK" if r["a5"]["independent_ok"] else "FAIL", r["a5"])
PY
  for p in $P4 $P5; do $R ceph osd pool rm $p $p --yes-i-really-really-mean-it >/dev/null; done
  $R ceph osd dump | grep -q "^flags.*\(noup\|noout\|norecover\|nobackfill\)" && { echo "flags left set"; $R ceph osd dump | grep ^flags; }
  for k in $(seq 120); do $R ceph health | grep -q HEALTH_OK && break; sleep 5; done
  echo "health $($R ceph health | head -1)"
done
$R ceph config rm mon mon_allow_pool_delete
$R ceph tell mon.* config set mon_allow_pool_delete false >/dev/null 2>&1
echo "=== DONE $(date -u +%FT%TZ)"; grep -h '"independent_ok"' $D/trial-*.json | sort | uniq -c
