#!/usr/bin/env bash
# rc Phase 0: vault census of every OSD, one at a time, clean stop (SIGTERM), noout.
set -u
source /users/vlad777/research/replicavault/scripts/lib.sh
OUT=/data/rc-p0; mkdir -p $OUT/mnt
rv_require_cluster
ceph osd df -f json > $OUT/osd-df-before.json
ceph df detail -f json > $OUT/df-before.json
for n in $(osd_ids); do ceph tell osd.$n perf dump bluestore -f json > $OUT/perf-bluestore-osd$n.json; done
ceph osd set noout
for n in $(osd_ids); do
  rv_require_cluster
  wait_clean 900 || die "not clean before osd.$n"
  kill_osd $n TERM
  sudo -n python3 -I /data/rc-p0/rc-census.py $CEPH_BUILD/bin/ceph-objectstore-tool $CEPH_BUILD/dev/osd$n $n $OUT/mnt/osd$n >> $OUT/census.jsonl 2>>$OUT/census.err
  log "osd.$n census rc=$?"
  restart_osd $n
done
wait_clean 900
ceph osd unset noout
log done
