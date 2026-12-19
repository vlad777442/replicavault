#!/usr/bin/env bash
# Create the dyn-phase vstart cluster (notes/dyn/environment.md) in /data/dyn: 1 MON,
# 1 MGR, 6 BlueStore OSDs, block on an HDD partition (dyn-osdN), DB (and WAL in it) on an
# SSD partition (dyn-dbN). Refuses unless this is node0 of experiment "dyn", and refuses
# if /data/dyn exists.
#   scripts/dyn/make-cluster.sh            create
#   scripts/dyn/make-cluster.sh --finish   only the steps after vstart (mkfs race repaired)
# Binaries: /data/dyn/bin links to the build tree, except ceph-osd*, which are copies, so a
# rebuild never changes a running OSD.
set -euo pipefail
[[ $(cat /var/emulab/boot/nickname) == node0.dyn.* ]] || { echo "not the dyn node; refusing" >&2; exit 1; }
HERE=$(dirname "$(readlink -f "$0")")
SRC=${SRC:-/data/ceph/build}
DEST=${DEST:-/data/dyn}
PORT=${PORT:-45000}
OSDS=6
POLICY=/etc/ceph/replicavault-policy.conf

# /dev/disk/by-id path of the partition with GPT name $1. Not by-partlabel: those links can
# vanish once BlueStore data looks like a second signature (notes/eval/environment.md).
part() {
  local d l
  for d in $(lsblk -nrpo NAME,TYPE | awk '$2 == "part" {print $1}'); do
    [[ $(sudo -n sgdisk -i "${d##*[!0-9]}" "/dev/$(lsblk -no PKNAME "$d")" | sed -n "s/^Partition name: '\(.*\)'$/\1/p") == "$1" ]] || continue
    for l in /dev/disk/by-id/wwn-*; do
      [[ $(readlink -f "$l") == "$d" ]] && { echo "$l"; return 0; }
    done
  done
  echo "no partition named $1" >&2; return 1
}

if [[ ${1:-} != --finish ]]; then
  [[ -e $DEST ]] && { echo "$DEST exists; refusing" >&2; exit 1; }
  # PARTNAME comes from the kernel's GPT parser, not blkid
  echo 'SUBSYSTEM=="block", ENV{PARTNAME}=="dyn-osd*|dyn-db*", OWNER="'"$USER"'"' \
    | sudo -n tee /etc/udev/rules.d/90-rv-dyn.rules >/dev/null
  sudo -n udevadm control --reload
  blk=(); db=()
  for i in $(seq 0 $((OSDS - 1))); do
    b=$(part "dyn-osd$i"); d=$(part "dyn-db$i")
    for x in "$b" "$d"; do sudo -n chown "$USER" "$(readlink -f "$x")"; done
    blk+=("$b"); db+=("$d")
  done
  mkdir -p "$DEST/bin"
  for f in "$SRC"/bin/*; do
    case $(basename "$f") in
      ceph-osd) cp "$f" "$DEST/bin/" ;;
      ceph-osd.*) ;;
      *) ln -s "$f" "$DEST/bin/" ;;
    esac
  done
  ln -s "$SRC/lib" "$DEST/lib"
  c=$(git -C "$SRC/.." rev-parse HEAD)
  cp "$DEST/bin/ceph-osd" "$DEST/bin/ceph-osd.rc-eval"; echo "$c" > "$DEST/bin/ceph-osd.rc-eval.commit"
  printf 'rc-eval %s %s\n' "$c" "$(sha256sum "$DEST/bin/ceph-osd" | cut -c1-16)" > "$DEST/bin/ceph-osd.build"
  sudo -n install -d -o root -g root -m 0755 /etc/ceph
  [[ -e $POLICY ]] || sudo -n install -o root -g root -m 0644 "$HERE/policy-base.conf" "$POLICY"
  # the evaluation's retention profile (scripts/eval/deploy/profiles/rv-full-wallep.conf)
  extra=()
  while IFS= read -r l; do
    l=${l%%#*}; [[ $l == *=* ]] || continue
    k=$(xargs <<<"${l%%=*}"); v=$(xargs <<<"${l#*=}")
    extra+=(-o "$k = $v")
  done < "$HERE/../eval/deploy/profiles/rv-full-wallep.conf"
  cd "$SRC"
  VSTART_DEST=$DEST CEPH_BIN=$DEST/bin CEPH_LIB=$DEST/lib CEPH_PORT=$PORT \
    MON=1 MGR=1 OSD=$OSDS MDS=0 RGW=0 NFS=0 \
    ../src/vstart.sh --new -x --localhost --bluestore --without-dashboard \
    --bluestore-devs "$(IFS=,; echo "${blk[*]}")" --bluestore-db-devs "$(IFS=,; echo "${db[*]}")" \
    "${extra[@]}" > /data/logs/vstart-dyn.log 2>&1 \
    || { echo "vstart failed: /data/logs/vstart-dyn.log (mkfs race? then repair, --finish)" >&2; exit 1; }
fi

sed -n 's/^ *fsid = //p' "$DEST/ceph.conf" > "$HERE/fsid"
source "$HERE/env.sh"
rv_require_cluster
log "fsid $RV_EXPECTED_FSID"
for n in $(osd_ids); do
  for _ in $(seq 60); do [[ $(_osd_up "$n") == 1 ]] && break; sleep 2; done
  [[ $(_osd_up "$n") == 1 ]] || die "osd.$n down after vstart (mkfs race?)"
done
ceph balancer off >/dev/null
ceph osd pool create rvtest 32 32 replicated --autoscale-mode=off >/dev/null
ceph osd pool set rvtest size 3 >/dev/null; ceph osd pool set rvtest min_size 2 >/dev/null
ceph osd pool application enable rvtest rados >/dev/null
wait_clean 600 || die "not clean"
ceph osd metadata -f json | python3 -c '
import json, sys
bad = 0
for m in json.load(sys.stdin):
    print("osd.%s" % m["id"], *("%s=%s" % (k, m.get(k)) for k in ("bluefs_db_rotational", "bluestore_bdev_rotational",
          "bluestore_allocation_from_file", "bluefs_db_size", "bluefs_db_devices", "bluestore_bdev_devices")))
    bad += m.get("bluefs_db_rotational") != "0" or m.get("bluestore_bdev_rotational") != "1"
sys.exit(bad > 0)' || die "device types not as expected"
log "cluster ready: fsid $RV_EXPECTED_FSID"
