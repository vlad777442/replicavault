set -euo pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; . scripts/eval/deploy/env.sh
D=results/eval/e1/dev/rvrestore-3-rbd; mkdir -p $D
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
[[ $($S ceph fsid) == $(expected_fsid) ]] || { echo "FAIL fsid"; exit 1; }
for p in e3b e3b-r; do $S ceph osd pool create $p 32 >/dev/null; $S rbd pool init $p; done
$S python3 scripts/eval/wl.py rbd-create --pool e3b --image img1 --size 1G --files 32 --seed 31 --out $D/M.json
$S ceph osd pool ls detail -f json | python3 -c 'import json,sys;print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="e3b"][0])' > $D/id
$S rbd rm --no-progress e3b/img1
sleep 5; date +%s.%N > $D/before
echo "deleted img1 at $(date -u +%FT%TZ), pool id $(cat $D/id)"
$S python3 scripts/eval/rv-restore.py export --pool-ids $(cat $D/id) --dir $D --no-fsck
$S python3 scripts/eval/rv-restore.py select --dir $D --before $(cat $D/before)
$S python3 scripts/eval/rv-restore.py rbd --dir $D --pool-id $(cat $D/id) --image img1 --dest-pool e3b-r --dest-image img1
$S python3 scripts/eval/wl.py rbd-verify --pool e3b-r --image img1 --out $D/R.json
$S python3 scripts/eval/wl.py check --actual $D/R.json --expect M=$D/M.json --out $D/C.json
echo ALL_DONE
