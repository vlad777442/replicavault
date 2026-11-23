#!/usr/bin/env bash
# Pool-deletion scenario helpers (g01-g04, g07). Source after common.sh.
#
# A run: g_create_pool -> gpool.py write -> g_snapshot_holders -> g_delete_pool
# (waits until every up OSD has finished, timed) -> [g_restart_all] -> g_scan_all
# -> gpool.py check -> [g_restore_sample]. On the pgd build the checks are
# "retire"; on vanilla "remove" (no collection of the pool left anywhere), which
# validates the script (CLAUDE.md rule 8).

GPOOL=$SCEN_DIR/gpool.py
G_PGS=${G_PGS:-32}

g_check_mode() {
  case $MODE in
    pgd|ow|rc) echo retire ;;   # ow: built on pgd, pool deletion unchanged; rc: built on ow
    vanilla) echo remove ;;
    *) die "pool-deletion scenarios need the pgd or vanilla build (installed: $MODE)" ;;
  esac
}

pool_id_of() {
  ceph osd pool ls detail -f json | python3 -c 'import json,sys
print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$1"
}

# g_create_pool NAME [PGS]: replicated, size 3, autoscale off, application rados
g_create_pool() {
  local name=$1 pgs=${2:-$G_PGS}
  ceph osd pool create "$name" "$pgs" "$pgs" replicated >/dev/null || die "create $name"
  ceph osd pool set "$name" pg_autoscale_mode off >/dev/null
  ceph osd pool application enable "$name" rados >/dev/null
  wait_clean 600 || die "$name not clean after create"
}

# g_snapshot_holders POOL FILE: {pgid: acting} for the pool, taken while clean
g_snapshot_holders() {
  ceph pg ls-by-pool "$1" -f json | python3 "$GPOOL" holders > "$2"
}

# osd_num_pgs N: PGs instantiated on osd.N (includes PGs still deleting)
osd_num_pgs() {
  ceph tell "osd.$1" status -f json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["num_pgs"])'
}

# g_expected_pgs HOLDERS -> JSON {osd: num_pgs expected once the pool's PGs are gone},
# from each up OSD's current num_pgs minus the pool's PGs it holds
g_expected_pgs() {
  local n res="{"
  for n in $(osd_ids); do
    osd_pid "$n" >/dev/null || continue
    res+="\"$n\": $(osd_num_pgs "$n"),"
  done
  python3 -c 'import json,sys
now = json.loads(sys.argv[1]); h = json.load(open(sys.argv[2]))
print(json.dumps({o: c - sum(int(o) in a for a in h.values()) for o, c in now.items()}))' "${res%,}}" "$1"
}

# g_wait_pgs EXPECTED_JSON [timeout]: until every listed OSD has that many PGs
g_wait_pgs() {
  local exp=$1 timeout=${2:-1800} start=$SECONDS n want ok
  while (( SECONDS - start < timeout )); do
    ok=1
    for n in $(python3 -c 'import json,sys; print(*json.loads(sys.argv[1]))' "$exp"); do
      want=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$exp" "$n")
      [[ $(osd_num_pgs "$n") == "$want" ]] || { ok=0; break; }
    done
    (( ok )) && return 0
    sleep 0.5
  done
  return 1
}

# g_delete_pool POOL HOLDERS -> prints {"seconds": wall time until every up OSD
# dropped the pool's PGs, "rm_epoch_time": ...}; dies if that never happens
g_delete_pool() {
  local pool=$1 holders=$2 exp t0
  exp=$(g_expected_pgs "$holders")
  t0=$(date +%s.%N)
  ceph osd pool rm "$pool" "$pool" --yes-i-really-really-mean-it >/dev/null || die "pool rm $pool"
  g_wait_pgs "$exp" 1800 || die "pool $pool: PGs not gone after 1800 s (expected $exp)"
  python3 -c 'import json,sys,time; print(json.dumps({"seconds": round(time.time()-float(sys.argv[1]), 3), "rm_at": float(sys.argv[1]), "expected_num_pgs": json.loads(sys.argv[2])}))' "$t0" "$exp"
}

# g_retired_lines POOL_ID -> JSON {osd: [[time, pgid, loop, objects], ...]} logged this run
g_retired_lines() {
  local n
  for n in $(osd_ids); do
    tail -c +"$(( $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], 0))' "$WORK/offsets-$RUN.json" "$n") + 1 ))" \
      "$CEPH_BUILD/out/osd.$n.log" 2>/dev/null | grep "replicavault: retired pool=$1 " || true
  done | python3 -c '
import collections, json, re, sys
out = collections.defaultdict(list)
for l in sys.stdin:
    m = re.search(r"^(\S+) .* retired pool=\d+ pg=(\S+) osd=(\d+) .* loop=(\w)(?: trigger=\S+)? epoch=\d+ objects=(\d+)", l)
    if m:
        out[m.group(3)].append([m.group(1), m.group(2), m.group(4), int(m.group(5))])
print(json.dumps(out))'
}

# g_health_codes -> sorted JSON list of current health check codes
g_health_codes() {
  ceph health detail -f json | python3 -c 'import json,sys; print(json.dumps(sorted(json.load(sys.stdin).get("checks", {}))))'
}

# g_restart_all: restart every up OSD once, one at a time (noout), waiting clean
g_restart_all() {
  local n
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    osd_pid "$n" >/dev/null || continue
    kill_osd "$n" TERM >/dev/null 2>&1
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart"
  done
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || true
}

# g_scan_all PGIDS(csv) OUT: stop each OSD in turn, scan its retired collections of
# those PGs (and report unretired ones), restart it
g_scan_all() {
  local pgids=$1 out=$2 n
  : > "$out"
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    osd_pid "$n" >/dev/null || continue
    kill_osd "$n" TERM >/dev/null 2>&1
    python3 "$SCEN_DIR/../vault-scan.py" "${RV_SCAN_COT:-$CEPH_BUILD/bin/ceph-objectstore-tool.ow}" "$CEPH_BUILD/dev/osd$n" \
      "$n" "$WORK/mnt$n" --retired-only --pgids "$pgids" >> "$out" || log "scan of osd.$n failed"
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart after scan"
  done
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || true
}

# g_pool_pgs_listed POOL_ID -> number of PGs of that pool the mgr still reports
g_pool_pgs_listed() {
  ceph pg dump pgs_brief -f json 2>/dev/null | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
print(sum(1 for p in d if p["pgid"].split(".")[0] == sys.argv[1]))' "$1"
}
