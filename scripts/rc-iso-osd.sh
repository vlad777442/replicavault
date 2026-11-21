#!/usr/bin/env bash
# One extra OSD on a freshly created store, in its own CRUSH root, running a build of its
# own (Vlad, 2026-11-20, decisions 3 and 4): the runs that need a store no rc binary or rc
# tool has opened (r03's ow reproduction, r11's destructive ow parts), and r07's real
# out-of-space test, without touching the six cluster OSDs. Order on it: r03 ow, r11 ow
# destructive, r07 real-full, recreating the store between them.
#
#   scripts/rc-iso-osd.sh create BUILD [GIB]   # osd.N, bin/ceph-osd.BUILD, GIB GiB block (20)
#   scripts/rc-iso-osd.sh destroy              # stop, purge, remove its directory and conf section
#   scripts/rc-iso-osd.sh recreate BUILD [GIB]
#
# Layout: CRUSH root rv-iso, host node5-iso, rule rv-iso (replicated, failure domain osd);
# pools for it: `ceph osd pool create NAME PG PG replicated rv-iso`, size 1. The OSD gets
# its own [osd.N] section in ceph.conf (crush location, block size, no fsck on mount), and
# a line "N BUILD" in $RV_ISO_FILE (lib.sh): osd_ids leaves it out, restart_osd starts it
# from bin/ceph-osd.BUILD. mkfs runs with that same binary, so an ow store is created by
# ow and never opened by rc.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

ISO_ROOT=rv-iso
ISO_HOST=node5-iso
conf_tag() { echo "# rc-iso-osd osd.$1"; }

iso_id() { [[ -s $RV_ISO_FILE ]] && cut -d' ' -f1 "$RV_ISO_FILE" | head -1; }

create() {
  local build=$1 gib=${2:-20} n uuid key dir
  [[ -x $CEPH_BUILD/bin/ceph-osd.$build ]] || die "bin/ceph-osd.$build missing"
  [[ -z $(iso_id) ]] || die "an iso OSD exists already (osd.$(iso_id)); destroy it first"
  rv_require_cluster
  uuid=$(uuidgen)
  key=$("$CEPH_BUILD/bin/ceph-authtool" --gen-print-key)
  n=$(ceph osd new "$uuid" -i <(printf '{"cephx_secret": "%s"}' "$key")) || die "osd new"
  [[ $n =~ ^[0-9]+$ ]] || die "osd new returned '$n'"
  dir=$CEPH_BUILD/dev/osd$n
  [[ ! -e $dir ]] || die "$dir exists"
  mkdir -p "$dir"
  {
    echo
    conf_tag "$n"
    echo "[osd.$n]"
    echo "        host = node5"
    echo "        crush location = root=$ISO_ROOT host=$ISO_HOST"
    echo "        bluestore fsck on mount = false"
    echo "        bluestore block size = $(( gib << 30 ))"
    conf_tag "$n"
  } >> "$CEPH_CONF"
  ceph osd crush add-bucket "$ISO_ROOT" root >/dev/null 2>&1 || true
  ceph osd crush add-bucket "$ISO_HOST" host >/dev/null 2>&1 || true
  ceph osd crush move "$ISO_HOST" root="$ISO_ROOT" >/dev/null 2>&1 || true
  ceph osd crush rule ls | grep -qx "$ISO_ROOT" \
    || ceph osd crush rule create-replicated "$ISO_ROOT" "$ISO_ROOT" osd >/dev/null || die "crush rule"
  (cd "$CEPH_BUILD" && "bin/ceph-osd.$build" -i "$n" -c "$CEPH_CONF" --mkfs --key "$key" --osd-uuid "$uuid" \
     > "$CEPH_BUILD/out/osd-mkfs.$n.log" 2>&1) || die "mkfs osd.$n (out/osd-mkfs.$n.log)"
  printf '[osd.%s]\n        key = %s\n' "$n" "$key" > "$dir/keyring"
  echo "$n $build" > "$RV_ISO_FILE"
  printf '%s %s %s\n' "$build" "$(cat "$CEPH_BUILD/bin/ceph-osd.$build.commit" 2>/dev/null || echo ?)" \
    "$(sha256sum "$CEPH_BUILD/bin/ceph-osd.$build" | cut -c1-16)" > "$dir/build"
  restart_osd "$n"
  ceph osd crush tree | grep -q "osd.$n" || die "osd.$n not in the CRUSH map"
  log "iso osd.$n: build $build, ${gib} GiB, root $ISO_ROOT, rule $ISO_ROOT"
}

destroy() {
  local n
  n=$(iso_id) || true
  [[ -n $n ]] || { log "no iso OSD"; return 0; }
  rv_require_cluster
  # never one of the six cluster OSDs
  [[ $n -ge 6 ]] || die "iso OSD id $n < 6; refusing"
  local pools
  pools=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys
rules = {r["rule_name"]: r["rule_id"] for r in json.loads(sys.argv[1])}
print(" ".join(p["pool_name"] for p in json.load(sys.stdin) if p["crush_rule"] == rules.get("rv-iso")))' \
    "$(ceph osd crush rule dump -f json)")
  [[ -z $pools ]] || die "pools still on $ISO_ROOT: $pools"
  if osd_pid "$n" >/dev/null; then kill_osd "$n" TERM; fi
  ceph osd purge "$n" --yes-i-really-mean-it >/dev/null || die "purge osd.$n"
  # the store is a plain directory of files (never a mount)
  ! mountpoint -q "$CEPH_BUILD/dev/osd$n" || die "osd$n is a mount point"
  rm -rf --one-file-system "$CEPH_BUILD/dev/osd$n"
  python3 - "$CEPH_CONF" "$(conf_tag "$n")" <<'EOF'
import sys
p, tag = sys.argv[1], sys.argv[2]
lines = open(p).read().split("\n")
idx = [i for i, l in enumerate(lines) if l == tag]
if len(idx) == 2:
    lo = idx[0] - 1 if idx[0] > 0 and lines[idx[0] - 1] == "" else idx[0]
    del lines[lo:idx[1] + 1]
    open(p, "w").write("\n".join(lines))
EOF
  : > "$RV_ISO_FILE"
  log "iso osd.$n destroyed"
}

case ${1:-} in
  create) shift; create "$@" ;;
  destroy) destroy ;;
  recreate) shift; destroy; create "$@" ;;
  *) die "usage: $0 create BUILD [GIB] | destroy | recreate BUILD [GIB]" ;;
esac
