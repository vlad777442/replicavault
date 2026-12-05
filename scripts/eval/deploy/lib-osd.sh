# OSD device and creation helpers (sourced after env.sh).

# config_devsets CONFIG HOST -> lines "block_path db_path|-"
config_devsets() {
  local d=/dev/disk/by-partlabel
  case $1 in
    A) echo "$d/$PL_HDD0 $d/$PL_DB0"
       echo "$d/$PL_HDD1 $d/$PL_DB1" ;;
    B) echo "$d/$PL_FLASH -" ;;
    *) die "config must be A or B" ;;
  esac
}

# Every OSD partition must exist (prep-disks.sh) and be unmounted.
host_devices_safe() {   # host_devices_safe HOST
  on "$1" "set -e
    for l in $PL_HDD0 $PL_HDD1 $PL_DB0 $PL_DB1 $PL_FLASH; do
      p=/dev/disk/by-partlabel/\$l; test -b \$p || { echo \"no \$l: run prep-disks.sh\" >&2; exit 1; }
      if lsblk -nr -o MOUNTPOINT \$p | grep -q .; then echo \"\$l mounted\" >&2; exit 1; fi
    done
    mountpoint -q /var/lib/ceph/mon || { echo '/var/lib/ceph/mon not mounted' >&2; exit 1; }"
}

# Wipe one OSD partition: zero its head and the BlueStore label copies (1, 10, 100 GiB).
# No discard: it would undo the SSD's preconditioning (ground rule 13). Only rv-* OSD
# partitions are accepted.
wipe_dev() {   # wipe_dev HOST PATH
  on "$1" "set -e; d=\$(readlink -f $2)
    l=\$(lsblk -dn -o PARTLABEL \$d)
    case \$l in rv-hdd[01]|rv-db[01]|rv-flash) ;; *) echo \"refuse \$d (partlabel '\$l')\" >&2; exit 1;; esac
    wipefs -aq \$d; sz=\$(blockdev --getsize64 \$d)
    dd if=/dev/zero of=\$d bs=1M count=200 oflag=direct status=none
    for g in 1 10 100; do
      [ \$((g*1073741824+1048576)) -le \$sz ] && dd if=/dev/zero of=\$d bs=1M count=1 seek=\$((g*1024)) oflag=direct status=none
    done; true"
}

# create_osd HOST BLOCK DB|- : manual BlueStore mkfs, then start the unit. Prints the id.
create_osd() {
  local h=$1 block=$2 db=$3 uuid secret id
  uuid=$(uuidgen)
  secret=$(/usr/local/bin/ceph-authtool --gen-print-key)
  id=$(echo "{\"cephx_secret\": \"$secret\"}" | ceph osd new "$uuid" -i -)
  [[ $id =~ ^[0-9]+$ ]] || die "osd new: '$id'"
  wipe_dev "$h" "$block"
  [[ $db == - ]] || wipe_dev "$h" "$db"
  on "$h" "set -e; d=/var/lib/ceph/osd/ceph-$id
    rm -rf \$d; mkdir -p \$d
    ln -s $block \$d/block
    $( [[ $db == - ]] || echo "ln -s $db \$d/block.db" )
    printf '[osd.%s]\n\tkey = %s\n' $id '$secret' > \$d/keyring; chmod 600 \$d/keyring
    echo bluestore > \$d/type
    /usr/local/sbin/rv-prestart osd.$id
    . /usr/local/lib/rv-env
    ceph-osd --cluster ceph -i $id --mkfs --osd-uuid $uuid --osd-data \$d --no-mon-config \
      --setuser ceph --setgroup ceph > /var/log/ceph/mkfs-osd.$id.log 2>&1 \
      || { tail -20 /var/log/ceph/mkfs-osd.$id.log >&2; exit 1; }
    systemctl start rv-ceph@osd.$id" >&2
  echo "$id"
}

osd_ids_on() {   # osd_ids_on HOST
  on "$1" "ls /var/lib/ceph/osd 2>/dev/null | sed -n 's/^ceph-//p'"
}
