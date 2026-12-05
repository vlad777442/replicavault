#!/usr/bin/env bash
# Validation of rv-early.py on an rc-eval primary (about 50 minutes):
#   ed  deletes of 40 objects: expected ok (present before the deadline, released after)
#   ew  overwrites of 20 objects (records): expected ok
#   en  NEGATIVE CONTROL: deletes of 40 objects, then root shortens en's windows to 1 min,
#       so the OSDs release them long before the manifest's deadline: expected early
# Policy for the test: T1 = 30 min, T2 = 20 min (pre-probes from 10 min, at most 8 serial
# probes before the 20-min deadlines). The deploy default policy is restored at the end.
#   test-rv-early.sh <outdir>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/deploy/env.sh"
. /usr/local/lib/rv-env
OUT=${1:?outdir}; mkdir -p "$OUT"; OUT=$(readlink -f "$OUT")
E="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
WL="$E python3 $RV_REPO/scripts/eval/wl.py"; RE="$E python3 $RV_REPO/scripts/eval/rv-early.py"
C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "not the primary"
[[ $(sudo sed -n 's/^build=//p' $STATE) == rc-eval ]] || die "needs the rc-eval build"

policy() {   # policy FILE: install on every OSD host (root:root 0644), wait for the re-read
  for h in "${OSD_HOSTS[@]}"; do
    scp -q "$1" root@$h:/tmp/rv-policy.new
    on $h "install -o root -g root -m 0644 /tmp/rv-policy.new /etc/ceph/replicavault-policy.conf"
  done
  read -t 40 < <(tail -f /dev/null) || true   # rv_policy_check_interval = 30
}
for p in ed ew en; do $C osd pool create $p 16 >/dev/null; $C osd pool application enable $p rados >/dev/null; done
EN=$($C osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="en"][0])')
cat > "$OUT/policy-test.conf" <<EOF
# test-rv-early.sh: T1 30 min, T2 20 min
[global]
version = 1
freeze = false
vault_warn_ratio = 0.30

[default]
windows = 30m 20m 0
EOF
policy "$OUT/policy-test.conf"
$WL rados-write --pool ed --count 40 --size 65536 --out $OUT/ed.m0.json >/dev/null
$WL rados-write --pool en --count 40 --size 65536 --out $OUT/en.m0.json >/dev/null
$WL rados-write --pool ew --count 40 --size 65536 --out $OUT/ew.m0.json >/dev/null
log "incident"
$RE stamp --out $OUT/s0.json
$E python3 - $OUT <<'EOP'
import json, sys, rados
o = sys.argv[1]
c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
for p in ("ed", "en"):
    io = c.open_ioctx(p)
    for n in json.load(open("%s/%s.m0.json" % (o, p)))["items"]:
        io.remove_object(n)
EOP
$WL rados-modify --pool ew --manifest $OUT/ew.m0.json --op overwrite --fraction 0.5 --len 4096 --out $OUT/ew.m1.json >/dev/null
$RE stamp --out $OUT/s1.json
python3 -c "import json; m=json.load(open('$OUT/ew.m1.json')); json.dump(sorted(c['name'] for c in m['changes']), open('$OUT/ew.names.json','w'))"
for p in ed en; do sudo chmod a+r $OUT/$p.m0.json; done
$RE expect --pool ed --kind delete --names $OUT/ed.m0.json --s0 $OUT/s0.json --s1 $OUT/s1.json --out $OUT/ed.expect.json
$RE expect --pool en --kind delete --names $OUT/en.m0.json --s0 $OUT/s0.json --s1 $OUT/s1.json --out $OUT/en.expect.json
$RE expect --pool ew --kind record --names $OUT/ew.names.json --s0 $OUT/s0.json --s1 $OUT/s1.json --out $OUT/ew.expect.json
# the negative control: root shortens en's windows; the OSDs release en at their next pass
cp "$OUT/policy-test.conf" "$OUT/policy-shortened.conf"
printf '\n[pool %s]\nwindows = 1m 1m 0\n' "$EN" >> "$OUT/policy-shortened.conf"
policy "$OUT/policy-shortened.conf"
log "probes (about 45 min)"
$RE run --expect $OUT/ed.expect.json $OUT/ew.expect.json $OUT/en.expect.json --dir $OUT/probes --margin 600 | tee $OUT/run.log
for p in ed ew en; do
  $RE judge --expect $OUT/$p.expect.json --dir $OUT/probes --out $OUT/$p.judge.json | sed "s/^/$p: /" | tee -a $OUT/summary.txt || true
done
policy "$RV_REPO/scripts/eval/deploy/policy-default.conf"
for p in ed ew en; do $C tell 'mon.*' config set mon_allow_pool_delete true >/dev/null; $C osd pool rm $p $p --yes-i-really-really-mean-it >/dev/null; done
$C config rm mon mon_allow_pool_delete 2>/dev/null || true
log "done: $OUT/summary.txt"
