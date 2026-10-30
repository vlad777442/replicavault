#!/usr/bin/env bash
# Create the vstart cluster used by the scenarios, from scratch, in /data/zc:
# 1 MON, 1 MGR, $OSDS BlueStore OSDs (file-backed block on /data, HDD), with each
# OSD's DB and WAL moved to the SSD (/ssd-zc/osdN) so BlueStore runs with
# allocation-from-file and rebuilds the allocator from onodes after a crash
# (notes/zc/step1.md Q6; notes/environment.md). vstart makes a 1 GiB DB
# (src/vstart.sh:876); on the SSD it is grown to $DB_SIZE with bluefs-bdev-expand, so
# RocksDB does not spill to the HDD (BLUEFS_SPILLOVER). Then the test pool rvtest.
#
#   scripts/make-zc-cluster.sh                 # refuses if /data/zc already exists
#   scripts/make-zc-cluster.sh --after-vstart  # continue after fixing the vstart --mkfs
#                                              # race by hand (notes/environment.md)
#
# Binaries: /data/zc/bin holds symlinks to /data/ceph/build/bin/*, except ceph-osd and
# ceph-osd.<build>, which are real copies (scripts/use-build.sh installs one of them).
# Prints the new fsid; set RV_EXPECTED_FSID in scripts/lib.sh to it.
set -euo pipefail
HERE=$(dirname "$(readlink -f "$0")")   # before the cd below: $0 may be relative

SRC=${SRC:-/data/ceph/build}
DEST=${DEST:-/data/zc}
SSD=${SSD:-/ssd-zc}
OSDS=${OSDS:-6}
PORT=${PORT:-44000}
DB_SIZE=${DB_SIZE:-6G}   # 6 OSDs x (6 GiB DB + 1 GiB WAL) fits the root SSD with room left

if [[ ${1:-} != --after-vstart ]]; then
[[ -e $DEST ]] && { echo "$DEST exists; refusing" >&2; exit 1; }
mkdir -p "$DEST/bin"
for f in "$SRC"/bin/*; do
  case $(basename "$f") in
    ceph-osd|ceph-osd.*) cp "$f" "$DEST/bin/" ;;
    *) ln -s "$f" "$DEST/bin/" ;;
  esac
done
ln -s "$SRC/lib" "$DEST/lib"
cp "$DEST/bin/ceph-osd.zc" "$DEST/bin/ceph-osd"

cd "$SRC"
VSTART_DEST=$DEST CEPH_BIN=$DEST/bin CEPH_LIB=$DEST/lib CEPH_PORT=$PORT \
  MON=1 MGR=1 OSD=$OSDS MDS=0 RGW=0 NFS=0 \
  ../src/vstart.sh --new -x --localhost --bluestore --without-dashboard \
  > /data/vstart-zc.log 2>&1 || {
    echo "vstart failed; see /data/vstart-zc.log. If it is the --mkfs race, rerun the" >&2
    echo "logged mkfs commands, start those OSDs, then rerun with --after-vstart" >&2
    exit 1; }
fi

export RV_EXPECTED_FSID=$("$DEST/bin/ceph" -c "$DEST/ceph.conf" fsid 2>/dev/null)
export CEPH_BUILD=$DEST
source "$HERE/lib.sh"
log "fsid $RV_EXPECTED_FSID"

for n in $(osd_ids); do
  for i in $(seq 1 300); do [[ $(_osd_up "$n") == 1 ]] && break; sleep 2; done
  [[ $(_osd_up "$n") == 1 ]] || die "osd.$n down after vstart (mkfs race? notes/environment.md)"
done

# Move DB and WAL of each OSD to the SSD, one OSD at a time.
for n in $(osd_ids); do
  kill_osd "$n" TERM
  d=$DEST/dev/osd$n
  mkdir -p "$SSD/osd$n"
  for k in db wal; do
    mv "$d/block.$k.file" "$SSD/osd$n/block.$k.file"
    ln -sfn "$SSD/osd$n/block.$k.file" "$d/block.$k"
    ln -sfn "$SSD/osd$n/block.$k.file" "$d/block.$k.file"
  done
  truncate -s "$DB_SIZE" "$SSD/osd$n/block.db.file"
  "$DEST/bin/ceph-bluestore-tool" bluefs-bdev-expand --path "$d" >> /data/vstart-zc.log 2>&1 \
    || die "bluefs-bdev-expand osd.$n"
  restart_osd "$n"
done

ceph osd pool create rvtest 32 32 replicated --autoscale-mode=off >/dev/null
ceph osd pool set rvtest size 3 >/dev/null
ceph osd pool set rvtest min_size 2 >/dev/null
ceph osd pool application enable rvtest rados >/dev/null
wait_clean 600 || die "not clean"

ceph osd metadata -f json | python3 -c '
import json,sys
bad = 0
for m in json.load(sys.stdin):
    keys = ("bluefs_db_rotational","bluefs_wal_rotational","bluestore_bdev_rotational","bluestore_allocation_from_file","bluefs_db_size")
    print("osd.%s" % m["id"], *("%s=%s" % (k, m.get(k)) for k in keys))
    bad += m.get("bluefs_db_rotational") != "0" or m.get("bluefs_wal_rotational") != "0"
sys.exit(1 if bad else 0)' || die "some OSD has a rotational DB or WAL"
log "cluster ready: fsid $RV_EXPECTED_FSID"
