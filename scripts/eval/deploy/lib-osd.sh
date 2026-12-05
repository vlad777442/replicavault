# OSD device and creation helpers (sourced after env.sh).

# Partitions are named by their GPT names and resolved on each host by /usr/local/sbin/rv-part
# (files/rv-part), which reads the partition tables directly. Never by-partlabel: udev drops
# those links when an OSD partition's contents also match another signature (2026-12-05).

# config_devsets CONFIG HOST -> lines "block_label db_label|-"
config_devsets() {
  case $1 in
    A) echo "$PL_HDD0 $PL_DB0"
       echo "$PL_HDD1 $PL_DB1" ;;
    B) echo "$PL_FLASH -" ;;
    A5) # config A on B5's LVM thin volumes (files/rv-b5 setup): the dm-linear top devices
       echo "/dev/mapper/rvb5top-$PL_HDD0 /dev/mapper/rvb5top-$PL_DB0"
       echo "/dev/mapper/rvb5top-$PL_HDD1 /dev/mapper/rvb5top-$PL_DB1" ;;
    *) die "config must be A, B or A5" ;;
  esac
}

# Every OSD partition must exist (prep-disks.sh) and be unmounted.
host_devices_safe() {   # host_devices_safe HOST
  on "$1" "set -e
    for l in $PL_HDD0 $PL_HDD1 $PL_DB0 $PL_DB1 $PL_FLASH; do
      p=\$(/usr/local/sbin/rv-part \$l) && test -b \$p || { echo \"no \$l: run prep-disks.sh\" >&2; exit 1; }
      if lsblk -nr -o MOUNTPOINT \$p | grep -q .; then echo \"\$l mounted\" >&2; exit 1; fi
    done
    mountpoint -q /var/lib/ceph/mon || { echo '/var/lib/ceph/mon not mounted' >&2; exit 1; }"
}

# Wipe one OSD partition: zero its head and the BlueStore label copies (1, 10, 100 GiB).
# No discard: it would undo the SSD's preconditioning (ground rule 13). Only rv-* OSD
# partitions are accepted.
wipe_dev() {   # wipe_dev HOST LABEL|PATH
  on "$1" "set -e; x=$2
    case \$x in
      /dev/mapper/rvb5top-rv-*) d=\$(readlink -f \$x); l=b5 ;;   # B5's top device (files/rv-b5)
      /*) d=\$(readlink -f \$x); l=\$(/usr/local/sbin/rv-part --label \$d) ;;
      *) d=\$(readlink -f \$(/usr/local/sbin/rv-part \$x)); l=\$(/usr/local/sbin/rv-part --label \$d) ;;
    esac
    case \$l in rv-hdd[01]|rv-db[01]|rv-flash|b5) ;; *) echo \"refuse \$d (partlabel '\$l')\" >&2; exit 1;; esac
    wipefs -aq \$d; sz=\$(blockdev --getsize64 \$d)
    dd if=/dev/zero of=\$d bs=1M count=200 oflag=direct status=none
    for g in 1 10 100; do
      [ \$((g*1073741824+1048576)) -le \$sz ] && dd if=/dev/zero of=\$d bs=1M count=1 seek=\$((g*1024)) oflag=direct status=none
    done; true"
}

# create_osd HOST BLOCK_LABEL DB_LABEL|- : manual BlueStore mkfs, then start the unit. Prints the id.
create_osd() {
  local h=$1 block db uuid secret id
  resolve() { case $1 in /*) on "$h" "test -b $1" && echo "$1" ;; *) on "$h" "/usr/local/sbin/rv-part $1" ;; esac; }
  block=$(resolve "$2") || die "$h: no device $2"
  db=-; [[ $3 == - ]] || db=$(resolve "$3") || die "$h: no device $3"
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
