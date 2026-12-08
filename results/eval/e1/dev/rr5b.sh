set -euo pipefail
cd /users/vlad777/research/replicavault; . /usr/local/lib/rv-env; . scripts/eval/deploy/env.sh
D=results/eval/e1/dev/rvrestore-5b-cephfs; mkdir -p $D
S="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
[[ $($S ceph fsid) == $(expected_fsid) ]] || { echo "FAIL fsid"; exit 1; }
$S python3 scripts/eval/wl.py cephfs-write --dir /e5b --count 20 --size 3145728 --seed 51 --out $D/M.json
$S ceph osd pool ls detail -f json | python3 -c 'import json,sys;print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="cephfs_data"][0])' > $D/id
$S ceph tell mds.cephfs:0 flush journal >/dev/null; sleep 5
n0=$($S rados -p cephfs_data ls | wc -l); echo "data objects before rm: $n0"
for o in $($S rados -p cephfs_data ls | head -3); do echo "$o: $($S rados -p cephfs_data listxattr $o | tr "\n" " ")"; done
$S python3 - <<'PY'
import cephfs
fs = cephfs.LibCephFS(conffile="/etc/ceph/ceph.conf"); fs.mount(filesystem_name=b"cephfs")
def rmrf(p):
    d = fs.opendir(p)
    while True:
        e = fs.readdir(d)
        if e is None: break
        n = e.d_name.decode()
        if n in (".", ".."): continue
        q = p + "/" + n
        if e.is_dir(): rmrf(q)
        else: fs.unlink(q)
    fs.closedir(d); fs.rmdir(p)
rmrf("/e5b"); fs.unmount(); print("rm -rf /e5b done")
PY
for i in $(seq 1 60); do n=$($S rados -p cephfs_data ls | wc -l); [[ $n -le $((n0-20)) ]] && break; sleep 5; done
echo "data objects after purge: $n (waited ${i}x5 s)"
sleep 5; date +%s.%N > $D/before
$S python3 scripts/eval/rv-restore.py export --pool-ids $(cat $D/id) --dir $D --no-fsck
$S python3 scripts/eval/rv-restore.py select --dir $D --before $(cat $D/before)
$S python3 scripts/eval/rv-restore.py cephfs --dir $D --pool-id $(cat $D/id) --fs-name rfs5b --data-pool rfs5b_data --meta-pool rfs5b_meta
$S python3 scripts/eval/wl.py cephfs-read --fs rfs5b --dir /e5b --manifest $D/M.json --out $D/R.json
$S python3 scripts/eval/wl.py check --actual $D/R.json --expect M=$D/M.json --out $D/C.json
echo ALL_DONE
