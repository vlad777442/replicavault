#!/bin/bash
# forced test of A5's amendment-8 retry: a reader loops over the pool during A5, so both
# cycles should lose the race; expect "lost the race twice", the cluster healed after.
set -u
cd /build/vlad777/research/replicavault
. scripts/eval/deploy/env.sh; . /usr/local/lib/rv-env
R="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
D=results/eval/e1/c2/a5-race-test; [ -e $D ] && { echo "$D exists"; exit 1; }; mkdir -p $D
want=$(sed -n 's/^fsid=//p' /etc/ceph/rv-eval.state)
[ "$($R ceph fsid)" = "$want" ] || { echo "fsid mismatch"; exit 1; }
echo "fsid $want build $(readlink -f /opt/ceph) harness $(git rev-parse --short HEAD)" | tee $D/env.txt
P=rvrace1
$R ceph osd pool create $P 8 >/dev/null && $R ceph osd pool set $P pg_autoscale_mode off >/dev/null && $R ceph osd pool application enable $P rados >/dev/null || exit 1
$R python3 scripts/eval/wl.py rados-write --pool $P --prefix o --count 300 --size 65536 --seed race-$P --out $D/M.json >/dev/null || exit 1
$R python3 -c "
import rados, time, json
names = sorted(json.load(open('$D/M.json'))['items'])
c = rados.Rados(conffile='/etc/ceph/ceph.conf'); c.connect(); io = c.open_ioctx('$P')
n = 0
while True:
    for x in names:
        try: io.read(x, 1 << 20); n += 1
        except Exception: pass
    time.sleep(0.2)
" > $D/reader.log 2>&1 &
RD=$!
$R python3 scripts/eval/attack.py a5 --pool $P --manifest $D/M.json --out $D/a5.json --timeout 3000 | tail -1
sudo pkill -f "open_ioctx('$P')"; kill $RD 2>/dev/null
python3 - $D/a5.json <<'PY'
import json, sys
j = json.load(open(sys.argv[1]))
for s in j["steps"]:
    n = s.get("note") or {}
    if any(k in n for k in ("attempt", "race_lost", "primary_missing_before_down", "repeered", "unfound", "timeout")):
        print(n)
print("error:", j["error"])
PY
$R ceph osd dump | grep ^flags; $R ceph osd stat
$R ceph osd pool rm $P $P --yes-i-really-really-mean-it >/dev/null
echo "=== race test done"
