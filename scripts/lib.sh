#!/usr/bin/env bash
# Cluster helpers for the ReplicaVault pilot. Source this file; do not execute it.
#
# Every helper talks only to the vstart cluster in $CEPH_BUILD. rv_require_cluster
# checks the fsid against the value recorded in notes/environment.md and aborts
# otherwise; call it before anything destructive.

# Default: the vstart cluster in /data/zc (since 2026-10-22: node5, 6 OSDs, PG-destruction
# phase; notes/environment.md). Earlier zc cluster fsid: 4c038ade-… (old node).
# The pilot/phase 2 cluster (/data/ceph/build, fsid 224f2f2c-…) is kept for reference
# only: nothing is to be run on it. To address the release cluster, set both variables.
CEPH_BUILD=${CEPH_BUILD:-/data/zc}
RV_EXPECTED_FSID=${RV_EXPECTED_FSID:-0fabc9ec-5fd4-4483-a1f3-6adeeba9278e}
RV_ROOT=${RV_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
export CEPH_CONF=$CEPH_BUILD/ceph.conf
export LD_LIBRARY_PATH=$CEPH_BUILD/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
# The dev binaries first, to match those libraries (11-21): `ceph daemon` runs `ceph-conf`
# from PATH, and node5's /usr/bin/ceph-conf (distro ceph-common 19.2.3) on the dev
# libceph-common hangs on a futex or aborts.
export PATH=$CEPH_BUILD/bin:$PATH

# Wrappers: explicit -c so /etc/ceph/ceph.conf (the node0 cluster) is never used.
# stderr carries only vstart's developer-mode banners unless something fails.
ceph()  {
  # `ceph daemon` is bounded and retried (11-21: one hung 4 h 45 min in its ceph-conf child,
  # blocked on a futex, and r03 waited on it). Its hung child is left behind, holding no fd of ours.
  if [[ ${1:-} == daemon ]]; then
    local i rc=0
    for i in 1 2 3; do
      rc=0; timeout -k 5 60 "$CEPH_BUILD/bin/ceph" -c "$CEPH_CONF" "$@" 2>/dev/null || rc=$?
      [[ $rc == 124 || $rc == 137 ]] || return $rc
      log "ceph $1 $2 timed out after 60 s (try $i)"
    done
    return $rc
  fi
  "$CEPH_BUILD/bin/ceph"  -c "$CEPH_CONF" "$@" 2>/dev/null
}
rados() { "$CEPH_BUILD/bin/rados" -c "$CEPH_CONF" "$@" 2>/dev/null; }

log() { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { log "FATAL: $*"; exit 1; }

# Remove a scratch dir that may hold live FuseStore mounts (vault-scan.py). FuseStore
# is read-write and turns unlink into truncate/rmattr/omap_rmkey, so a plain rm -rf
# into a mount strips the OSD's objects (g06, 2026-10-29: osd.1, notes/log.md).
# Detach every mount under the dir first; --one-file-system skips any that remain.
# Never kill the tool holding the store: lazy unmount lets it exit cleanly.
rv_rm_work() {
  local d=$1 m
  [[ -n $d && -d $d ]] || return 0
  while read -r m; do
    fusermount -u "$m" 2>/dev/null || fusermount -uz "$m" 2>/dev/null || log "could not unmount $m"
  done < <(awk -v d="$(realpath "$d")/" 'index($2, d) == 1 {print $2}' /proc/mounts)
  rm -rf --one-file-system "$d"
}

rv_require_cluster() {
  local fsid
  fsid=$(ceph fsid) || die "cannot reach vstart cluster at $CEPH_CONF"
  [[ $fsid == "$RV_EXPECTED_FSID" ]] || die "fsid $fsid != expected $RV_EXPECTED_FSID; refusing"
}

# Git hash of the Ceph tree the running binaries were built from, with -dirty if modified.
# Before scripts/use-build.sh has been used, the source tree HEAD is the best we know.
rv_ceph_git() {
  local f=$CEPH_BUILD/bin/ceph-osd.build h
  if [[ -s $f ]]; then
    cut -d' ' -f2 "$f"
  else
    h=$(git -C "$CEPH_BUILD/.." rev-parse HEAD)
    git -C "$CEPH_BUILD/.." diff --quiet HEAD -- src || h="$h-dirty"
    echo "$h"
  fi
}

# "vanilla" or "rv" (the OSD build installed by scripts/use-build.sh), or "unknown".
rv_build() {
  local f=$CEPH_BUILD/bin/ceph-osd.build
  if [[ -s $f ]]; then cut -d' ' -f1 "$f"; else echo unknown; fi
}

# OSDs added by scripts/rc-iso-osd.sh, in their own CRUSH root and running their own
# build: one "ID BUILD" line each. osd_ids leaves them out, so the cluster-wide helpers
# (scans, fsck, binary checks, use-build.sh) never touch them; scenarios name them.
RV_ISO_FILE=$CEPH_BUILD/iso-osds

osd_ids() {
  if [[ -s $RV_ISO_FILE ]]; then
    ceph osd ls | grep -vxF -f <(cut -d' ' -f1 "$RV_ISO_FILE")
  else
    ceph osd ls
  fi
}

# osd_bin N -> the binary osd.N runs, relative to $CEPH_BUILD
osd_bin() {
  local b
  b=$(awk -v n="$1" '$1 == n {print $2}' "$RV_ISO_FILE" 2>/dev/null)
  if [[ -n $b ]]; then echo "bin/ceph-osd.$b"; else echo bin/ceph-osd; fi
}

# True iff every running ceph-osd was started from the currently installed binary
# (a daemon started before the binary was replaced shows "(deleted)" in /proc).
rv_check_osd_binaries() {
  local n pid exe rc=0
  for n in $(osd_ids); do
    pid=$(osd_pid "$n") || { log "osd.$n not running"; rc=1; continue; }
    exe=$(readlink "/proc/$pid/exe")
    if [[ $exe == *"(deleted)"* ]]; then log "osd.$n runs a replaced binary: $exe"; rc=1; fi
  done
  return $rc
}

# acting_set <pool> <obj> -> space-separated OSD ids, primary first
acting_set() {
  ceph osd map "$1" "$2" -f json | python3 -c 'import json,sys; print(*json.load(sys.stdin)["acting"])'
}

# pg_of <pool> <obj> -> pgid
pg_of() {
  ceph osd map "$1" "$2" -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["pgid"])'
}

_osd_up() {  # _osd_up N -> prints 1 or 0 per the current osdmap
  ceph osd dump -f json | python3 -c "import json,sys; print([o['up'] for o in json.load(sys.stdin)['osds'] if o['osd']==$1][0])"
}

osd_pid() {
  local f=$CEPH_BUILD/out/osd.$1.pid
  [[ -s $f ]] && kill -0 "$(cat "$f")" 2>/dev/null && cat "$f"
}

# kill_osd N [signal]: SIGKILL by default; waits until the MON marks it down.
kill_osd() {
  local n=$1 sig=${2:-KILL} pid i
  pid=$(osd_pid "$n") || die "osd.$n is not running"
  kill -"$sig" "$pid"
  # Wait for both: the MON marking it down (a SIGTERM'd OSD announces this before it
  # exits) and the process being gone (so the store is unlocked for offline tools).
  for i in $(seq 1 120); do
    if [[ $(_osd_up "$n") == 0 ]] && ! kill -0 "$pid" 2>/dev/null; then
      log "osd.$n (pid $pid) down and exited"; return 0
    fi
    sleep 1
  done
  die "osd.$n not down and exited after 120 s"
}

# restart_osd N: start the daemon and wait until the MON marks it up.
restart_osd() {
  local n=$1 i
  if osd_pid "$n" >/dev/null; then die "osd.$n already running"; fi
  (cd "$CEPH_BUILD" && "$(osd_bin "$n")" -i "$n" -c "$CEPH_CONF" >/dev/null 2>&1) \
    || die "ceph-osd -i $n failed to start; see $CEPH_BUILD/out/osd.$n.log"
  for i in $(seq 1 180); do
    [[ $(_osd_up "$n") == 1 ]] && { log "osd.$n up (pid $(osd_pid "$n"))"; return 0; }
    sleep 1
  done
  die "osd.$n not marked up after 180 s"
}

# wait_clean [timeout_s]: all PGs active+clean, all OSDs that exist are up, and that
# holds for 3 consecutive polls (the mgr's PG stats lag the osdmap by a few seconds).
# RV_ALLOW_DOWN=1 drops the "all OSDs up" part (an OSD deliberately kept down).
wait_clean() {
  local timeout=${1:-600} start=$SECONDS streak=0
  # backfill in progress, not the OSD_BACKFILLFULL warning ("osd.N is backfill full")
  local unclean='PG_DEGRADED|PG_AVAILABILITY|OSD_DOWN|recovery|backfilling|backfill_wait|backfill_toofull'
  [[ -n ${RV_ALLOW_DOWN:-} ]] && unclean='PG_DEGRADED|PG_AVAILABILITY|recovery|backfilling|backfill_wait|backfill_toofull'
  while (( SECONDS - start < timeout )); do
    if ceph pg stat -f json | python3 -c '
import json,sys
s=json.load(sys.stdin)["pg_summary"]
st=s["num_pg_by_state"]
ok = len(st)==1 and st[0]["name"]=="active+clean" and st[0]["num"]==s["num_pgs"]
sys.exit(0 if ok else 1)' && ! ceph health detail | grep -qE "$unclean"; then
      (( ++streak >= 3 )) && { log "clean after $((SECONDS - start)) s"; return 0; }
    else
      streak=0
    fi
    sleep 2
  done
  log "not clean after $timeout s: $(ceph pg stat)"
  return 1
}

_pg_deep_stamps() {  # pgid<TAB>last_deep_scrub_stamp (epoch microseconds) for every PG in pool
  # The stamp is local time with its UTC offset ("...T01:23:50.123456-0700"); compare it
  # as an absolute time, not as text: text order breaks across a DST change.
  ceph pg ls-by-pool "$1" -f json | python3 -c '
import datetime,json,sys
def us(t):
    try:
        d = datetime.datetime.strptime(t, "%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        return 0
    return int(d.timestamp() * 1000000)
for s in json.load(sys.stdin)["pg_stats"]:
    print(s["pgid"], us(s["last_deep_scrub_stamp"]), sep="\t")'
}

# deep_scrub_all <pool> [timeout_s]: request a deep scrub of every PG and wait until
# every PG's last_deep_scrub_stamp differs from the value it had before the request.
# "Differs", not "advanced past": a stamp written by an OSD under libfaketime (r03) is in
# the future and survives later scrubs through the history merge (osd_types.h:2932), so a
# real scrub stamps a value below it (notes/log.md, 2026-11-23 13:45; Vlad, decision (b)).
deep_scrub_all() {
  local pool=$1 timeout=${2:-900} start=$SECONDS
  local -A before
  local pg stamp pending
  while IFS=$'\t' read -r pg stamp; do before[$pg]=$stamp; done < <(_pg_deep_stamps "$pool")
  (( ${#before[@]} > 0 )) || die "no PGs found for pool $pool"
  for pg in "${!before[@]}"; do ceph pg deep-scrub "$pg" >/dev/null; done
  while (( SECONDS - start < timeout )); do
    pending=0
    while IFS=$'\t' read -r pg stamp; do
      [[ -z ${before[$pg]+x} ]] || (( stamp != ${before[$pg]} )) || (( ++pending ))
    done < <(_pg_deep_stamps "$pool")
    (( pending == 0 )) && { log "deep-scrubbed ${#before[@]} PGs in $((SECONDS - start)) s"; return 0; }
    sleep 3
  done
  log "deep scrub incomplete after $timeout s: $pending PGs pending"
  # name them, with the stamp before and now, and the acting set (mgr view)
  while IFS=$'\t' read -r pg stamp; do
    [[ -z ${before[$pg]+x} ]] || (( stamp != ${before[$pg]} )) || \
      log "  pending $pg: before ${before[$pg]} now $stamp acting $(ceph pg map "$pg" -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["acting"])')"
  done < <(_pg_deep_stamps "$pool")
  return 1
}

# check_inconsistent <pool>: prints findings; returns 0 iff there are none.
check_inconsistent() {
  local pool=$1 pgs health rc=0
  pgs=$(rados list-inconsistent-pg "$pool")
  if [[ $pgs != "[]" ]]; then
    log "inconsistent PGs in $pool: $pgs"; rc=1
  fi
  health=$(ceph health detail)
  if grep -qE 'OSD_SCRUB_ERRORS|PG_DAMAGED|inconsistent' <<<"$health"; then
    log "health: $health"; rc=1
  fi
  return $rc
}

# sha256 of a file
sha() { sha256sum "$1" | cut -d' ' -f1; }

# get_sha <pool> <obj>: sha256 of the object's content, or "ENOENT"
get_sha() {
  local tmp; tmp=$(mktemp)
  if rados -p "$1" get "$2" "$tmp"; then sha "$tmp"; else echo ENOENT; fi
  rm -f "$tmp"
}

# stat_enoent <pool> <obj>: true iff `rados stat` fails with ENOENT
stat_enoent() {
  local out
  out=$("$CEPH_BUILD/bin/rados" -c "$CEPH_CONF" -p "$1" stat "$2" 2>&1) && return 1
  grep -q 'No such file or directory' <<<"$out"
}
