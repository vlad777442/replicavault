set -euo pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; . scripts/eval/deploy/env.sh
D=results/eval/e1/dev/rvrestore-2
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
[[ $($S ceph fsid) == $(expected_fsid) ]] || { echo "FAIL fsid"; exit 1; }
mv $D/before $D/before.pre-deletes
$S ceph config set mon mon_allow_pool_delete true
$S ceph osd pool rm e2u e2u --yes-i-really-really-mean-it
$S ceph config set mon mon_allow_pool_delete false
sleep 5; date +%s.%N > $D/before
echo "incident end $(date -u +%FT%TZ), ids $(cat $D/ids)"
$S python3 scripts/eval/rv-restore.py export --pool-ids $(cat $D/ids) --dir $D --no-fsck
$S python3 scripts/eval/rv-restore.py select --dir $D --before $(cat $D/before)
I=($(tr , ' ' < $D/ids))
$S python3 scripts/eval/rv-restore.py write --dir $D --map ${I[0]}=e2t-r,${I[1]}=e2u-r
for x in t u; do
  $S python3 scripts/eval/wl.py rados-read --pool e2$x --pool-out e2$x-r --manifest $D/M-$x.json --out $D/R-$x.json
  $S python3 scripts/eval/wl.py check --actual $D/R-$x.json --expect M=$D/M-$x.json --out $D/C-$x.json
done
echo ALL_DONE
