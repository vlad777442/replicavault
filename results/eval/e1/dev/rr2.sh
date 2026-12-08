set -euo pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; . scripts/eval/deploy/env.sh
D=results/eval/e1/dev/rvrestore-2; mkdir -p $D
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
[[ $($S ceph fsid) == $(expected_fsid) ]] || { echo "FAIL fsid"; exit 1; }
for p in e2t e2u e2t-r e2u-r; do $S ceph osd pool create $p 32 >/dev/null; $S ceph osd pool application enable $p rados >/dev/null; done
$S python3 scripts/eval/wl.py rados-write --pool e2t --prefix o --count 40 --size 65536 --seed 21 --out $D/M-t.json
$S python3 scripts/eval/wl.py rados-write --pool e2u --prefix o --count 20 --size 1048576 --seed 22 --out $D/M-u.json
$S ceph osd pool ls detail -f json | python3 -c 'import json,sys;print(",".join(str(p["pool_id"]) for p in json.load(sys.stdin) if p["pool_name"] in ("e2t","e2u")))' > $D/ids
sleep 2; date +%s.%N > $D/before
for i in $(seq 0 19); do $S rados -p e2t rm $(printf o%06d $i); done
$S ceph osd pool rm e2u e2u --yes-i-really-really-mean-it
echo "deleted at $(date -u +%FT%TZ), ids $(cat $D/ids)"
$S python3 scripts/eval/rv-restore.py export --pool-ids $(cat $D/ids) --dir $D --no-fsck
$S python3 scripts/eval/rv-restore.py select --dir $D --before $(cat $D/before)
I=($(tr , ' ' < $D/ids))
$S python3 scripts/eval/rv-restore.py write --dir $D --map ${I[0]}=e2t-r,${I[1]}=e2u-r
for x in t u; do
  $S python3 scripts/eval/wl.py rados-read --pool e2$x --pool-out e2$x-r --manifest $D/M-$x.json --out $D/R-$x.json
  $S python3 scripts/eval/wl.py check --actual $D/R-$x.json --expect M=$D/M-$x.json --out $D/C-$x.json
done
echo ALL_DONE
