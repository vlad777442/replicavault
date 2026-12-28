#!/usr/bin/env bash
# Phase 5: the evaluation's SSD partitions on node1-node4, and nothing else. The evaluation's
# prep-disks.sh also partitions sdb and sda's free space; Vlad approved the SSDs only.
# Also makes lib-osd.sh (this node's copy) check only the partitions that exist here.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/guard.sh"
. "$(dirname "$(readlink -f "$0")")/../../eval/deploy/env.sh"
for h in "${OSD_HOSTS[@]}"; do
  on "$h" "set -e
    [ \"\$(cat /var/emulab/boot/nickname)\" = $h.vlad777-332410.scidm-PG0 ] || { echo wrong experiment >&2; exit 1; }
    if [ -b /dev/disk/by-partlabel/rv-mon ]; then echo 'layout exists, skipped'; exit 0; fi
    [ \"\$(lsblk -dn -o ROTA $SSD | tr -d ' ')\" = 0 ] && [ -z \"\$(wipefs -n $SSD)\" ] && [ \"\$(lsblk -n $SSD | wc -l)\" = 1 ] || { echo '$SSD not an empty SSD' >&2; exit 1; }
    smartctl -a $SSD > /root/smart-start.txt || true
    for x in rv-mon:20G rv-db0:60G rv-db1:60G rv-flash:300G; do sgdisk -n 0:0:+\${x#*:} -c 0:\${x%:*} -t 0:8300 $SSD >/dev/null; done
    partx -u $SSD; udevadm settle
    mkfs.ext4 -q -L rvmon /dev/disk/by-partlabel/rv-mon; mkdir -p /var/lib/ceph/mon
    echo 'PARTLABEL=rv-mon /var/lib/ceph/mon ext4 defaults,noatime,nofail 0 0' >> /etc/fstab
    systemctl daemon-reload; mount /var/lib/ceph/mon
    chronyc makestep >/dev/null
    grep -E 'Wearout|Reallocated_S|Power_On|Host_Writes' /root/smart-start.txt
    lsblk -o NAME,SIZE,ROTA,PARTLABEL,MOUNTPOINT $SSD" 2>&1 | sed "s/^/[$h] /"
done
sudo chronyc makestep >/dev/null
sed -i 's/for l in \$PL_HDD0 \$PL_HDD1 \$PL_DB0 \$PL_DB1 \$PL_FLASH; do/for l in $PL_FLASH; do/' "$EVAL_DEPLOY/lib-osd.sh" "$EVAL_DEPLOY/teardown.sh"
grep -n 'for l in \$PL_' "$EVAL_DEPLOY/lib-osd.sh" "$EVAL_DEPLOY/teardown.sh"
