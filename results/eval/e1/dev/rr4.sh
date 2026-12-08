set -euo pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; . scripts/eval/deploy/env.sh
D=results/eval/e1/dev/rvrestore-4-rgw; mkdir -p $D
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
[[ $($S ceph fsid) == $(expected_fsid) ]] || { echo "FAIL fsid"; exit 1; }
B=e4bkt; DP=default.rgw.buckets.data
$S python3 scripts/eval/wl.py rgw-write --bucket $B --create --prefix s --count 10 --size 16384 --seed 41 --out $D/M-s.json
$S python3 scripts/eval/wl.py rgw-write --bucket $B --prefix l --count 10 --size 6291456 --seed 42 --out $D/M-l.json
$S ceph osd pool ls detail -f json | python3 -c 'import json,sys;print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="'$DP'"][0])' > $D/id
$S radosgw-admin bucket list --bucket $B | python3 -c 'import json,sys;print("\n".join(o["name"] for o in json.load(sys.stdin)))' > $D/keys
for k in $(cat $D/keys); do $S radosgw-admin object rm --bucket $B --object $k; done
$S radosgw-admin gc process --include-all
sleep 5; date +%s.%N > $D/before
echo "deleted $(wc -l < $D/keys) keys at $(date -u +%FT%TZ); data pool id $(cat $D/id); left in bucket: $($S radosgw-admin bucket list --bucket $B | python3 -c 'import json,sys;print(len(json.load(sys.stdin)))')"
$S python3 scripts/eval/rv-restore.py export --pool-ids $(cat $D/id) --dir $D --no-fsck
$S python3 scripts/eval/rv-restore.py select --dir $D --before $(cat $D/before)
$S python3 scripts/eval/rv-restore.py rgw --dir $D --pool-id $(cat $D/id) --data-pool $DP --bucket $B
for x in s l; do
  $S python3 scripts/eval/wl.py rgw-read --bucket $B --manifest $D/M-$x.json --out $D/R-$x.json
  $S python3 scripts/eval/wl.py check --actual $D/R-$x.json --expect M=$D/M-$x.json --out $D/C-$x.json
done
echo ALL_DONE
