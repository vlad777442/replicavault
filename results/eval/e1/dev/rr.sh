set -o pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; D=results/eval/e1/dev/rvrestore-1
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
$S python3 scripts/eval/rv-restore.py export --pool-ids $(cat $D/ids) --dir $D --no-fsck || echo EXPORT_FAILED
$S python3 scripts/eval/rv-restore.py select --dir $D --before $(cat $D/before) || exit 1
$S python3 scripts/eval/rv-restore.py write --dir $D --map 111=e1t-r,112=e1u-r || exit 1
for x in t u; do
  $S python3 scripts/eval/wl.py rados-read --pool e1$x --pool-out e1$x-r --manifest $D/M-$x.json --out $D/R-$x.json
  $S python3 scripts/eval/wl.py check --actual $D/R-$x.json --expect M=$D/M-$x.json --out $D/C-$x.json
done
echo ALL_DONE
