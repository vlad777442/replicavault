set -euo pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; . scripts/eval/deploy/env.sh
D=results/eval/e1/dev/rvrestore-7-ow; mkdir -p $D
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
[[ $($S ceph fsid) == $(expected_fsid) ]] || { echo "FAIL fsid"; exit 1; }
$S ceph osd pool create e7o 8 >/dev/null; $S ceph osd pool application enable e7o rados >/dev/null
for p in e7b e7r; do $S ceph osd pool create $p 8 >/dev/null; $S rbd pool init $p; done
$S python3 scripts/eval/wl.py rados-write --pool e7o --prefix o --count 30 --size 65536 --seed 71 --out $D/M0-o.json
$S python3 scripts/eval/wl.py rbd-create --pool e7b --image img --size 1G --files 16 --big-files 1 --seed 72 --out $D/M0-b.json
$S python3 scripts/eval/rv-epochs.py watch --every 10 --out $D/epochs.jsonl > /dev/null 2>&1 &
W=$!; trap "sudo kill $W 2>/dev/null || true" EXIT
sleep 15
E=$($S python3 scripts/eval/rv-epochs.py wait --margin 5 | tail -1); echo "E: $E"
$S python3 scripts/eval/wl.py rados-modify --pool e7o --manifest $D/M0-o.json --op overwrite --fraction 0.3 --seed 73 --out $D/M1-o.json
$S python3 scripts/eval/wl.py rbd-modify --pool e7b --image img --manifest $D/M0-b.json --fraction 0.1 --seed 74 --out $D/M1-b.json
sleep 3; T=$(date +%s.%N); echo $T > $D/at
$S python3 scripts/eval/attack.py a7 --pool e7o --manifest $D/M1-o.json --out $D/atk-a7.json
$S python3 scripts/eval/attack.py a6 --image e7b/img --mode full --out $D/atk-a6.json
echo "incident $(date -u +%TZ) (started $T)"; sleep 20
python3 -c "import json; print(json.dumps({'at': $T, 'epochs': '$D/epochs.jsonl', 'jobs': [{'pool': 'e7o', 'names': sorted(json.load(open('$D/M0-o.json'))['items'])}, {'pool': 'e7b', 'image': 'img'}]}))" > $D/ow-jobs.json
IDS=$($S ceph osd pool ls detail -f json | python3 -c 'import json,sys;print(",".join(str(p["pool_id"]) for p in json.load(sys.stdin) if p["pool_name"] in ("e7o","e7b")))')
$S python3 scripts/eval/rv-restore.py export --pool-ids $IDS --dir $D --no-fsck --ow-jobs $D/ow-jobs.json
$S ceph osd pool create e7o-r 8 >/dev/null; $S ceph osd pool application enable e7o-r rados >/dev/null
$S python3 scripts/eval/rv-restore.py ow-write --dir $D --pool e7o --dest-pool e7o-r
$S python3 scripts/eval/rv-restore.py ow-write --dir $D --pool e7b --image img --dest-pool e7r --dest-image img
$S python3 scripts/eval/wl.py rados-read --pool e7o --pool-out e7o-r --manifest $D/M0-o.json --out $D/R-o.json
$S python3 scripts/eval/wl.py check --actual $D/R-o.json --expect M0=$D/M0-o.json --expect M1=$D/M1-o.json --out $D/C-o.json
$S python3 scripts/eval/wl.py rbd-verify --pool e7r --image img --out $D/R-b.json
$S python3 scripts/eval/wl.py check --actual $D/R-b.json --expect M0=$D/M0-b.json --expect M1=$D/M1-b.json --out $D/C-b.json
echo ALL_DONE
