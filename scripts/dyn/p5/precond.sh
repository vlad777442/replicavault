#!/usr/bin/env bash
# Phase 5: precondition the four rv-flash partitions (EVAL rule 13): one full sequential write,
# then 4 KiB random writes in 10-min legs until three in a row are within 10 % (at most 12 legs).
# Only rv-flash is written; no cluster may exist. JSON per host in OUT.   precond.sh OUT
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/guard.sh"; . "$(dirname "$(readlink -f "$0")")/../../eval/deploy/env.sh"
OUT=$1; mkdir -p "$OUT"
sudo test -e "$STATE" && die "a cluster is recorded in $STATE"
for h in "${OSD_HOSTS[@]}"; do
  on "$h" "[ \"\$(cat /var/emulab/boot/nickname)\" = $h.vlad777-332410.scidm-PG0 ] && ! pgrep -x ceph-osd >/dev/null" || die "$h: wrong node or an OSD runs"
  ( on "$h" "set -e; d=\$(readlink -f \$(/usr/local/sbin/rv-part rv-flash)); [ \"\$(/usr/local/sbin/rv-part --label \$d)\" = rv-flash ]
     smartctl -a /dev/sdc > /root/smart-precond-before.txt || true
     fio --name=seq --filename=\$d --direct=1 --ioengine=libaio --rw=write --bs=1m --iodepth=32 --output-format=json | jq -c '{leg:\"seq\",bw:.jobs[0].write.bw_bytes,s:(.jobs[0].job_runtime/1000)}'
     p=''; for i in \$(seq 12); do
       x=\$(fio --name=r\$i --filename=\$d --direct=1 --ioengine=libaio --rw=randwrite --bs=4k --iodepth=32 --norandommap --randrepeat=0 --time_based --runtime=600 --output-format=json | jq '.jobs[0].write.iops|floor')
       echo \"{\\\"leg\\\":\$i,\\\"iops\\\":\$x}\"; p=\"\$p \$x\"
       echo \$p | awk 'NF>=3{a=\$NF;b=\$(NF-1);c=\$(NF-2);m=a>b?a:b;m=m>c?m:c;n=a<b?a:b;n=n<c?n:c; exit !((m-n)/m<=0.10)} NF<3{exit 1}' && { echo '{\"stable\":true}'; break; }
     done
     smartctl -a /dev/sdc > /root/smart-precond-after.txt || true" > "$OUT/precond-$h.jsonl" 2>&1; echo "$h rc=$?" ) &
done
wait; tail -n 3 "$OUT"/precond-*.jsonl; echo PRECONDDONE
