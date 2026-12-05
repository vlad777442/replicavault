#!/usr/bin/env bash
# Create the fixed partition layout on node1-node5 (once; idempotent: skips a host that has it).
#   node1-4: sdb rv-hdd0 1000G | sda free space rv-hdd1 1000G | sdc rv-mon 20G, rv-db0/1 60G, rv-flash 300G
#   node5:   sdb rv-bk0/1 500G | sda free space rv-bk2/3 500G | sdc rv-mon 20G, rv-bkdb0..3 60G
# Refuses a host whose disks are not as expected: OS on sda3, sdb and sdc empty.
#   prep-disks.sh [hosts...]
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
hosts=("$@"); [[ ${#hosts[@]} -gt 0 ]] || hosts=("${OSD_HOSTS[@]}" "$SECONDARY_HOST")
for h in "${hosts[@]}"; do
  [[ $h != "$CLIENT_HOST" ]] || die "not on $CLIENT_HOST"
  if [[ $h == "$SECONDARY_HOST" ]]; then
    hdd="rv-bk0:500G rv-bk1:500G"; os="rv-bk2:500G rv-bk3:500G"
    ssd="rv-mon:20G rv-bkdb0:60G rv-bkdb1:60G rv-bkdb2:60G rv-bkdb3:60G"
  else
    hdd="rv-hdd0:1000G"; os="rv-hdd1:1000G"; ssd="rv-mon:20G rv-db0:60G rv-db1:60G rv-flash:300G"
  fi
  on "$h" "set -e
    if [ -b /dev/disk/by-partlabel/rv-mon ]; then echo 'layout exists, skipped'; exit 0; fi
    [ \"\$(findmnt -no SOURCE /)\" = ${OSDISK}3 ] || { echo 'OS not on ${OSDISK}3' >&2; exit 1; }
    [ \"\$(lsblk -dn -o ROTA $SSD | tr -d ' ')\" = 0 ] && [ \"\$(lsblk -dn -o ROTA $HDD | tr -d ' ')\" = 1 ] || { echo 'unexpected disk types' >&2; exit 1; }
    for d in $HDD $SSD; do
      [ -z \"\$(wipefs -n \$d)\" ] && [ \"\$(lsblk -n \$d | wc -l)\" = 1 ] || { echo \"\$d not empty\" >&2; exit 1; }
    done
    for p in 1 2 3 99; do test -b ${OSDISK}\$p; done
    before=\$(sgdisk -p $OSDISK | awk '\$1 ~ /^(1|2|3|99)\$/ {print \$1,\$2,\$3}')
    sgdisk --backup=/root/sda-gpt-before-rv.bin $OSDISK >/dev/null
    mk() { d=\$1; shift; for x in \"\$@\"; do sgdisk -n 0:0:+\${x#*:} -c 0:\${x%:*} -t 0:8300 \$d >/dev/null; done; partx -u \$d; }
    mk $HDD $hdd; mk $SSD $ssd; mk $OSDISK $os
    udevadm settle
    [ \"\$before\" = \"\$(sgdisk -p $OSDISK | awk '\$1 ~ /^(1|2|3|99)\$/ {print \$1,\$2,\$3}')\" ] || { echo 'OS PARTITIONS CHANGED' >&2; exit 1; }
    mkfs.ext4 -q -L rvmon /dev/disk/by-partlabel/rv-mon
    mkdir -p /var/lib/ceph/mon
    grep -q PARTLABEL=rv-mon /etc/fstab || echo 'PARTLABEL=rv-mon /var/lib/ceph/mon ext4 defaults,noatime,nofail 0 0' >> /etc/fstab
    systemctl daemon-reload; mount /var/lib/ceph/mon
    lsblk -o NAME,SIZE,ROTA,PARTLABEL,MOUNTPOINT" 2>&1 | sed "s/^/[$h] /"
done
