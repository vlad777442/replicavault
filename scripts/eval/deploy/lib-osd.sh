# OSD device and creation helpers (sourced after env.sh).

# by-id path of a whole disk (stable across reboots)
disk_by_id() {   # disk_by_id HOST /dev/sdX
  on "$1" "for l in /dev/disk/by-id/ata-*; do case \$l in *-part*) continue;; esac; [ \"\$(readlink -f \$l)\" = $2 ] && { echo \$l; exit 0; }; done; exit 1"
}

# config_devsets CONFIG HOST -> lines "block_path db_path|-"
config_devsets() {
  case $1 in
    A) echo "$(disk_by_id "$2" $HDD0) /dev/disk/by-partlabel/$PL_DB0"
       echo "$(disk_by_id "$2" $HDD1) /dev/disk/by-partlabel/$PL_DB1" ;;
    B) echo "/dev/disk/by-partlabel/$PL_FLASH -" ;;
    *) die "config must be A or B" ;;
  esac
}

# Refuse to touch a host whose HDDs or rv partitions are mounted, in LVM, or swap.
host_devices_safe() {   # host_devices_safe HOST
  on "$1" "set -e
    for d in $HDD0 $HDD1; do
      if lsblk -nr -o MOUNTPOINT,FSTYPE \$d | grep -qE '^/|LVM2_member|swap'; then echo \"\$d in use\" >&2; exit 1; fi
    done
    for p in /dev/disk/by-partlabel/rv-*; do [ -e \"\$p\" ] || continue
      if lsblk -nr -o MOUNTPOINT \$p | grep -q '^/'; then echo \"\$p mounted\" >&2; exit 1; fi
    done"
}

# Remove every rv-* partition on the SSD, then create the ones CONFIG needs.
partition_config() {   # partition_config HOST CONFIG
  local h=$1 c=$2 mk
  case $c in
    A) mk="sgdisk -n 0:0:+$DB_SIZE -c 0:$PL_DB0 -t 0:8300 $SSD && sgdisk -n 0:0:+$DB_SIZE -c 0:$PL_DB1 -t 0:8300 $SSD" ;;
    B) mk="sgdisk -n 0:0:+$FLASH_SIZE -c 0:$PL_FLASH -t 0:8300 $SSD" ;;
  esac
  on "$h" "set -e
    for n in \$(sgdisk -p $SSD | awk '\$NF ~ /^rv-/ {print \$1}'); do sgdisk -d \$n $SSD >/dev/null; done
    # never touch the OS partitions: they must still be there
    for p in 1 2 3 99; do [ -b ${SSD}\$p ] || { echo 'OS partition missing' >&2; exit 1; }; done
    $mk >/dev/null
    partx -u $SSD; udevadm settle
    for l in \$(sgdisk -p $SSD | awk '\$NF ~ /^rv-/ {print \$NF}'); do test -b /dev/disk/by-partlabel/\$l; done"
}

# Wipe one OSD device: discard if it is the SSD, else zero its head (BlueStore label, DB).
wipe_dev() {   # wipe_dev HOST PATH
  on "$1" "set -e; d=\$(readlink -f $2)
    case \$d in ${SSD}[0-9]*) case \$d in ${SSD}1|${SSD}2|${SSD}3|${SSD}99) echo 'refuse OS partition' >&2; exit 1;; esac;; esac
    wipefs -aq \$d
    if [ \"\$(lsblk -dn -o ROTA \$d)\" = 0 ]; then blkdiscard -f \$d; else dd if=/dev/zero of=\$d bs=1M count=200 oflag=direct status=none; fi"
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
