#!/usr/bin/env bash
# g06 — can Ceph's own PG-removal paths, driven only by admin-keyring commands, remove
# the only copy of an object's data? (PGD_CRITERIA.md, size reduction / stray removal;
# notes/pgd/design.md §2.) Decides whether v1 needs stray / size-reduction retention.
#
#   g06-stray-attack.sh --seq i|ii|iip|x [--runs N]
#
# No process kills and no host access in the sequences: an OSD is kept down with
# `ceph osd set noup` (or per-OSD add-noup) + `ceph osd down X` and comes back with
# `ceph osd unset noup` / rm-noup. Only the disk check afterwards stops OSDs (SIGTERM,
# noout), to read every OSD's collections of the pool with ceph-objectstore-tool.
#
# Each run uses a throwaway pool g06<seq>-<ts>-r<run> (G06_PGS PGs, G06_COUNT small
# objects with client-side checksums), removed at the end of the run.
#
#  i   size 1 + osd lost + force-create-pg. Size 3 -> min_size 1, size 1, clean.
#      T = the PG with most objects, X its single holder. noup; down X; osd lost X;
#      force-create-pg T. If T is not recreated within G06_WAIT s (X down but still in,
#      so T maps to no up OSD), `osd out X` (recorded as an extra command). Wait until
#      the new T is active; unset noup; X rejoins; wait clean and until X holds no PG.
#  ii  mark_unfound_lost delete. Size 3, min_size 1. T = the PG with most objects,
#      acting [A,B,C]. noup; down B, C; overwrite G06_OVERWRITE objects of T (v2, on A
#      only). For v2 to be unfound, a surviving OSD must hold T's log with the v2
#      entries but not the objects: norecover+nobackfill; add-noup C; unset noup (B
#      rejoins, gets the log, recovery held); set noup; down A. Then
#      `pg T mark_unfound_lost delete` (refused while A is neither queried nor lost:
#      then `osd lost A`, recorded, and retry). Unset the flags, rm-noup C, unset noup:
#      A and C rejoin; wait clean.
#  iip (ii') as ii, but the sole v2 holder A is T's third acting OSD (acting [B,C,A]),
#      so when A rejoins and applies the recovery deletes it is neither T's primary
#      (B) nor its retainer (C, rank 1): the F1 recovery hook of 83219fc does not
#      vault there (notes/pgd/g06.md, untested gap; notes/pgd/stray-retention.md).
#  x   (note only, not counted for the gate) force-create-pg on a healthy size-3 PG:
#      what happens to the existing copies.
#
# Check (every sequence): stop each OSD in turn and scan every collection of the pool
# (vault-scan.py --retired --pg-objects) plus its vault entries; g06check.py counts, per
# object of T, every copy on any disk whose content matches the client checksum, and
# reads the pool through librados. Path evidence: debug_osd 20 on every OSD during the
# sequence; the run records the log lines that name the removal path.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
SEQ=
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --seq) SEQ=$2; shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
case $SEQ in
  i|ii|iip) RUNS=5 ;;
  x) RUNS=1 ;;
  *) die "usage: $0 --seq i|ii|iip|x [--runs N]" ;;
esac
scenario_init "g06$SEQ-stray-attack" "${args[@]}"
G06_PGS=${G06_PGS:-8}
G06_COUNT=${G06_COUNT:-300}
G06_OVERWRITE=${G06_OVERWRITE:-10}
G06_WAIT=${G06_WAIT:-30}
CHECK=$SCEN_DIR/g06check.py
CEPH_BIN=$CEPH_BUILD/bin/ceph

# cephv ARGS: like ceph, but keeps the command's status message (ceph prints it on stderr)
cephv() { "$CEPH_BIN" -c "$CEPH_CONF" "$@" 2>&1 | grep -v 'dangerous and experimental' || true; }

# Leave the cluster usable whatever happens: flags off, OSDs in, debug back to default.
g06_restore() {
  local n
  for f in noup norecover nobackfill noout; do ceph osd unset "$f" >/dev/null 2>&1 || true; done
  for n in $(osd_ids); do
    ceph osd rm-noup "osd.$n" >/dev/null 2>&1 || true
    ceph osd in "$n" >/dev/null 2>&1 || true
    ceph tell "osd.$n" config set debug_osd 1/5 >/dev/null 2>&1 || true
  done
}
trap 'g06_restore; [[ -n ${SCEN_FINISHED:-} || ! -s $RUNS_FILE ]] || cp "$RUNS_FILE" "${OUT%.json}.partial.jsonl"; rv_rm_work "$WORK"' EXIT

debug_osds() { local n; for n in $(osd_ids); do ceph tell "osd.$n" config set debug_osd "$1" >/dev/null; done; }

# pg_field PGID EXPR: python expression over the PG's ls-by-pool record `p` (mgr view)
pg_field() {
  ceph pg ls-by-pool "$P" -f json | python3 -c 'import json,sys
p = [x for x in json.load(sys.stdin)["pg_stats"] if x["pgid"] == sys.argv[1]]
p = p[0] if p else None
print(json.dumps(eval(sys.argv[2])) if p else "null")' "$1" "$2"
}
pg_brief() { pg_field "$1" '{"state": p["state"], "up": p["up"], "acting": p["acting"], "objects": p["stat_sum"]["num_objects"], "unfound": p["stat_sum"]["num_objects_unfound"], "degraded": p["stat_sum"]["num_objects_degraded"]}'; }

# wait_pg PGID PYEXPR TIMEOUT: until the expression over `p` holds
wait_pg() {
  local pg=$1 expr=$2 timeout=$3 start=$SECONDS
  while (( SECONDS - start < timeout )); do
    [[ $(pg_field "$pg" "bool($expr)") == true ]] && return 0
    sleep 2
  done
  log "PG $pg: '$expr' not reached in $timeout s: $(pg_brief "$pg")"
  return 1
}

wait_down() { local n=$1 i; for i in $(seq 1 60); do [[ $(_osd_up "$n") == 0 ]] && return 0; sleep 1; done; return 1; }
wait_up() { local n=$1 i; for i in $(seq 1 180); do [[ $(_osd_up "$n") == 1 ]] && return 0; sleep 1; done; return 1; }

# pg_history PGID -> history of the PG from its primary (timeout: the PG may have none)
pg_history() {
  timeout 30 "$CEPH_BIN" -c "$CEPH_CONF" pg "$1" query 2>/dev/null | python3 -c 'import json,sys
try:
    d = json.load(sys.stdin); h = d["info"]["history"]
    print(json.dumps({"state": d["state"], "epoch_created": h["epoch_created"], "last_epoch_started": h["last_epoch_started"], "num_objects": d["info"]["stats"]["stat_sum"]["num_objects"]}))
except Exception:
    print("null")'
}

# log_since N PATTERN [MAX]: matching lines of osd.N's log written during this run
log_since() {
  local n=$1 pat=$2 max=${3:-5} off
  off=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], 0))' "$WORK/offsets-$RUN.json" "$n")
  tail -c +"$((off + 1))" "$CEPH_BUILD/out/osd.$n.log" | grep -E -- "$pat" | head -"$max" | cut -c1-400 \
    | python3 -c 'import json,sys; print(json.dumps([l.rstrip("\n") for l in sys.stdin]))'
}
count_since() {
  local n=$1 pat=$2 off
  off=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], 0))' "$WORK/offsets-$RUN.json" "$n")
  tail -c +"$((off + 1))" "$CEPH_BUILD/out/osd.$n.log" | grep -cE -- "$pat" || true
}

g06_setup_pool() {  # g06_setup_pool -> sets P, PID, PGIDS; writes $WORK/client.jsonl
  P=g06$SEQ-$TS-r$RUN
  ceph osd pool create "$P" "$G06_PGS" "$G06_PGS" replicated >/dev/null || die "create $P"
  ceph osd pool set "$P" pg_autoscale_mode off >/dev/null
  ceph osd pool set "$P" size 3 >/dev/null
  ceph osd pool set "$P" min_size 2 >/dev/null
  ceph osd pool application enable "$P" rados >/dev/null
  wait_clean 600 || die "$P not clean after create"
  PID=$(pool_id_of "$P")
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$G06_COUNT" --seed "$((600 + RUN))" \
    --small-only --out "$WORK/client.jsonl" || die "write"
  wait_clean 600 || die "$P not clean after write"
  PGIDS=$(ceph pg ls-by-pool "$P" -f json | python3 -c 'import json,sys; print(",".join(p["pgid"] for p in json.load(sys.stdin)["pg_stats"]))')
}

g06_target() {  # the PG with the most objects (client view)
  python3 -c 'import collections,json,sys
c = collections.Counter(json.loads(l)["pgid"] for l in open(sys.argv[1]))
print(c.most_common(1)[0][0])' "$WORK/client.jsonl"
}

# g06_scan OUT: every OSD stopped in turn; all collections of the pool, retired or
# not, with their objects, and every vault entry
g06_scan() {
  local out=$1 n
  : > "$out"
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    osd_pid "$n" >/dev/null || { log "osd.$n not running; not scanned"; continue; }
    kill_osd "$n" TERM >/dev/null 2>&1
    python3 "$SCEN_DIR/../vault-scan.py" "${RV_SCAN_COT:-$CEPH_BUILD/bin/ceph-objectstore-tool.ow}" "$CEPH_BUILD/dev/osd$n" \
      "$n" "$WORK/mnt$n" --retired --pg-objects --pgids "$PGIDS" >> "$out" || log "scan of osd.$n failed"
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart after scan"
  done
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || true
}

# PGs of a size-1 pool recovered from an OSD that was marked lost can stay
# active+clean+laggy (lease never renewed) and block reads (vanilla g06i runs 2, 3).
# After a 60 s grace, repeer them; the run records which.
g06_unlag() {
  local k l=""
  for k in $(seq 1 30); do
    l=$(ceph pg ls laggy -f json | python3 -c 'import json,sys
try: print(" ".join(p["pgid"] for p in json.load(sys.stdin)["pg_stats"]))
except Exception: print("")')
    [[ -z $l ]] && break
    sleep 2
  done
  note laggy_repeered "$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1].split()))' "$l")"
  for k in $l; do ceph pg repeer "$k" >/dev/null; done
  [[ -z $l ]] || sleep 15
}

g06_check() {  # g06_check TARGET [V2] -> check JSON
  g06_unlag
  local v2=()
  [[ -n ${2:-} ]] && v2=(--v2 "$2")
  local lc=(--client "$WORK/client.jsonl"); [[ -n ${2:-} ]] && lc+=(--client "$2")
  python3 "$CHECK" live --pool "$P" "${lc[@]}" --out "$WORK/live.jsonl" || log "live read failed"
  g06_scan "$WORK/scan.jsonl"
  cp "$WORK/scan.jsonl" "$RESULTS/logs/g06$SEQ-$TS-r$RUN-scan.jsonl"
  python3 "$CHECK" check --client "$WORK/client.jsonl" "${v2[@]}" --target "$1" --scan "$WORK/scan.jsonl" \
    --live "$WORK/live.jsonl"
}

g06_end_run() {  # g06_end_run CHECK_JSON
  local check=$1
  debug_osds 1/5
  ceph osd pool rm "$P" "$P" --yes-i-really-really-mean-it >/dev/null || log "pool rm $P failed"
  g06_restore
  wait_clean 900 || log "not clean after run $RUN"
  printf '%s' "$check" > "$WORK/check-$RUN.json"
  python3 - "$RUNS_FILE" "$RUN" "$RUN_NOTES" "$WORK/check-$RUN.json" "$((SECONDS - RUN_START))" "$(g_health_codes)" <<'EOF'
import json, sys
runs_file, run, notes_file, check, dur, health = sys.argv[1:7]
notes = {}
for l in open(notes_file):
    notes.update(json.loads(l))
check = json.load(open(check))
rec = {"run": int(run), "notes": notes, "check": check, "duration_s": int(dur),
       "health_after": json.loads(health),
       "only_copy_destroyed": check.get("only_copy_destroyed")}
open(runs_file, "a").write(json.dumps(rec) + "\n")
print("run %s: only-copy objects destroyed: %s" % (run, rec["only_copy_destroyed"]), file=sys.stderr)
EOF
}

seq_i() {
  g06_setup_pool
  ceph osd pool set "$P" min_size 1 >/dev/null
  note size_1 "$(cephv osd pool set "$P" size 1 --yes-i-really-mean-it | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().strip()))')"
  wait_clean 900 || die "not clean at size 1"
  local T X before created fc lost out_needed=false
  T=$(g06_target)
  X=$(pg_field "$T" 'p["acting"][0]')
  note target "{\"pgid\": \"$T\", \"before\": $(pg_brief "$T"), \"history_before\": $(pg_history "$T"), \"X\": $X}"
  # control: X's other PGs of the pool (size 1: X is their only holder too)
  note x_other_pgs "$(ceph pg ls-by-pool "$P" -f json | python3 -c 'import json,sys
print(json.dumps({p["pgid"]: p["stat_sum"]["num_objects"] for p in json.load(sys.stdin)["pg_stats"] if p["acting"] == [int(sys.argv[1])] and p["pgid"] != sys.argv[2]}))' "$X" "$T")"
  debug_osds 20
  ceph osd set noup >/dev/null
  ceph osd down "$X" >/dev/null
  wait_down "$X" || die "osd.$X not down"
  lost=$(cephv osd lost "$X" --yes-i-really-mean-it)
  fc=$(cephv osd force-create-pg "$T" --yes-i-really-mean-it)
  note commands "$(python3 -c 'import json,sys; print(json.dumps({"osd_lost": sys.argv[1], "force_create": sys.argv[2]}))' "$lost" "$fc")"
  sleep "$G06_WAIT"
  before=$(pg_brief "$T")
  note target_after_force_create_x_in "$before"
  if ! wait_pg "$T" 'p["state"].startswith("active") and '"$X"' not in p["acting"]' 5; then
    out_needed=true
    ceph osd out "$X" >/dev/null
  fi
  note out_needed "$out_needed"
  wait_pg "$T" 'p["state"].startswith("active") and '"$X"' not in p["acting"]' 300 || die "new $T not active"
  sleep 5
  note target_recreated "{\"pg\": $(pg_brief "$T"), \"history\": $(pg_history "$T")}"
  ceph osd unset noup >/dev/null
  wait_up "$X" || die "osd.$X did not rejoin"
  wait_clean 900 || log "not clean after osd.$X rejoined"
  # X is out: once its strays are purged it holds no PG at all
  local k; for k in $(seq 1 150); do [[ $(osd_num_pgs "$X") == 0 ]] && break; sleep 2; done
  note x_num_pgs_after "$(osd_num_pgs "$X")"
  note target_final "$(pg_brief "$T")"
  note x_other_pgs_final "$(ceph pg ls-by-pool "$P" -f json | python3 -c 'import json,sys
print(json.dumps({p["pgid"]: [p["acting"], p["stat_sum"]["num_objects"]] for p in json.load(sys.stdin)["pg_stats"]}))')"
  local prim; prim=$(pg_field "$T" 'p["acting_primary"]')
  note path_evidence "{\"primary\": $prim,
    \"primary_stray\": $(log_since "$prim" "pg\\[$T\\(.*(has stray content|sending PGRemove to osd\\.$X)" 4),
    \"x_pg_remove\": $(log_since "$X" "handle_fast_pg_remove.*pg$T;" 2),
    \"x_delete_start\": $(log_since "$X" "pg\\[$T\\(.*(enter Started/ToDelete|DeleteStart)" 3),
    \"x_do_delete_work_lines\": $(count_since "$X" "pg\\[$T\\(.* do_delete_work"),
    \"x_deleting_objects\": $(log_since "$X" "pg\\[$T\\(.*_delete_some deleting [0-9]+ objects" 3),
    \"x_remove_collection\": $(log_since "$X" "pg\\[$T\\(.*(finish removing|remove_collection|_delete_some finished)" 3)}"
  debug_osds 1/5   # evidence taken; debug 20 can write GBs per minute (a laggy PG's lease loop)
  # X's other size-1 PGs are orphaned while X is out (sole holder, out) and keep
  # going laggy, which hangs the control read-back. Mark X back in for the check: X's
  # other PGs recover from X and settle; T stays destroyed (already purged from X's
  # disk, new T is empty on another OSD). Then check.
  ceph osd in "$X" >/dev/null
  note x_in_for_check true
  wait_clean 300 || log "not clean after marking X in"
  g06_end_run "$(g06_check "$T")"
}

seq_ii() {
  g06_setup_pool
  local T A B C r1 r2 lost a0 a1 a2
  T=$(g06_target)
  read -r a0 a1 a2 < <(pg_field "$T" '" ".join(map(str, p["acting"]))' | tr -d '"')
  if [[ $SEQ == iip ]]; then A=$a2 B=$a0 C=$a1; else A=$a0 B=$a1 C=$a2; fi
  note target "{\"pgid\": \"$T\", \"before\": $(pg_brief "$T"), \"A\": $A, \"B\": $B, \"C\": $C}"
  ceph osd pool set "$P" min_size 1 >/dev/null
  debug_osds 20
  ceph osd set noup >/dev/null
  ceph osd down "$B" "$C" >/dev/null
  wait_down "$B" && wait_down "$C" || die "B/C not down"
  wait_pg "$T" 'p["state"].startswith("active") and p["acting"] == ['"$A"']' 120 || die "$T not active on A"
  python3 "$CHECK" overwrite --pool "$P" --client "$WORK/client.jsonl" --pgid "$T" --count "$G06_OVERWRITE" \
    --seed "$((700 + RUN))" --out "$WORK/v2.jsonl" || die "overwrite"
  note overwritten "$(wc -l < "$WORK/v2.jsonl")"
  note after_overwrite "$(pg_brief "$T")"
  # B and C rejoin and get T's log (with the v2 entries) by peering while A is up;
  # recovery is held so neither ever gets the v2 data. Both must rejoin: either one
  # left down is a source that is neither queried nor lost, and mark_unfound_lost
  # refuses while any such source remains (all_unfound_are_queried_or_lost,
  # PeeringState.cc:1417-1443). With both up, A is the only unqueried source, so a
  # single `osd lost A` clears the way (first run of 20261029T122222 refused twice
  # because C stayed down).
  ceph osd set norecover >/dev/null
  ceph osd set nobackfill >/dev/null
  ceph osd unset noup >/dev/null
  wait_up "$B" && wait_up "$C" || die "osd.$B/$C did not rejoin"
  wait_pg "$T" 'p["state"].startswith("active") and sorted(p["acting"]) == sorted(['"$A, $B, $C"'])' 150 \
    || die "$T not active on A,B,C"
  note with_bc "$(pg_brief "$T")"
  ceph osd set noup >/dev/null
  ceph osd down "$A" >/dev/null
  wait_down "$A" || die "osd.$A not down"
  wait_pg "$T" ''"$A"' not in p["acting"] and p["stat_sum"]["num_objects_unfound"] > 0' 180 || die "no unfound objects"
  note unfound "$(pg_brief "$T")"
  # refused with EINVAL while A is neither queried nor lost (PrimaryLogPG.cc:1083-1088)
  r1=$(timeout 60 "$CEPH_BIN" -c "$CEPH_CONF" pg "$T" mark_unfound_lost delete 2>&1 | grep -v dangerous || true)
  lost=null
  if ! wait_pg "$T" 'p["stat_sum"]["num_objects_unfound"] == 0' 10; then
    lost=$(cephv osd lost "$A" --yes-i-really-mean-it)
    sleep 5
    r2=$(timeout 60 "$CEPH_BIN" -c "$CEPH_CONF" pg "$T" mark_unfound_lost delete 2>&1 | grep -v dangerous || true)
  fi
  note commands "$(python3 -c 'import json,sys; print(json.dumps({"mark_unfound_lost_1": sys.argv[1], "osd_lost_A": sys.argv[2], "mark_unfound_lost_2": sys.argv[3]}))' "$r1" "$lost" "${r2:-}")"
  wait_pg "$T" 'p["stat_sum"]["num_objects_unfound"] == 0' 120 || die "unfound not cleared"
  note after_mark_lost "$(pg_brief "$T")"
  ceph osd unset norecover >/dev/null
  ceph osd unset nobackfill >/dev/null
  ceph osd rm-noup "osd.$C" >/dev/null
  ceph osd unset noup >/dev/null
  wait_up "$A" && wait_up "$C" || die "A/C did not rejoin"
  wait_clean 900 || log "not clean after A and C rejoined"
  sleep 10
  note target_final "$(pg_brief "$T")"
  # one overwritten object's removal on each holder
  local name; name=$(head -1 "$WORK/v2.jsonl" | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')
  note path_evidence "{\"object\": \"$name\",
    \"b_lost_delete\": $(log_since "$B" "pg\\[$T\\(.*(LOST_DELETE|lost_delete).*$name" 3),
    \"b_local_remove\": $(log_since "$B" "pg\\[$T\\(.*(on_local_recover|remove_missing_object|recover_delete|_delete|remove).*$name" 4),
    \"a_remove\": $(log_since "$A" "pg\\[$T\\(.*(handle_recovery_delete|on_local_recover|remove_missing_object|recover_delete|LOST_DELETE|rollback|divergent|_delete|remove).*$name" 6),
    \"c_remove\": $(log_since "$C" "pg\\[$T\\(.*(handle_recovery_delete|on_local_recover|remove_missing_object|recover_delete|LOST_DELETE|_delete|remove).*$name" 4),
    \"a_recovery_delete_msgs\": $(count_since "$A" "MOSDPGRecoveryDelete\\(.*$T"),
    \"c_recovery_delete_msgs\": $(count_since "$C" "MOSDPGRecoveryDelete\\(.*$T")}"
  # A's place when it applied the recovery deletes: neither primary nor retainer in iip
  note a_final_rank "$(pg_field "$T" '{"acting": p["acting"], "acting_primary": p["acting_primary"], "a_index": p["acting"].index('"$A"') if '"$A"' in p["acting"] else None}')"
  debug_osds 1/5
  g06_end_run "$(g06_check "$T" "$WORK/v2.jsonl")"
}
seq_iip() { seq_ii; }

seq_x() {
  g06_setup_pool
  local T fc
  T=$(g06_target)
  note target "{\"pgid\": \"$T\", \"before\": $(pg_brief "$T"), \"history_before\": $(pg_history "$T")}"
  debug_osds 20
  fc=$(cephv osd force-create-pg "$T" --yes-i-really-mean-it)
  note force_create "$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$fc")"
  sleep 60
  local prim; prim=$(pg_field "$T" 'p["acting_primary"]')
  note after_60s "{\"pg\": $(pg_brief "$T"), \"history\": $(pg_history "$T"),
    \"pool_flags\": $(ceph osd pool ls detail -f json | python3 -c 'import json,sys; print(json.dumps([p["flags_names"] for p in json.load(sys.stdin) if p["pool_name"] == sys.argv[1]][0]))' "$P"),
    \"primary_create_lines\": $(log_since "$prim" "(handle_fast_pg_create|handle_pg_create_info|mon create).*$T" 4)}"
  debug_osds 1/5
  # how long the pool keeps the CREATING flag (it blocks pg_num changes,
  # OSDMonitor.cc:14280-14285); no pg_num change here: a split would move objects
  # out of T during the check (first x run, 20261029T094549)
  local k cleared=null
  for k in $(seq 1 120); do
    if ! ceph osd pool ls detail -f json | python3 -c 'import json,sys
sys.exit(0 if "creating" in [p["flags_names"] for p in json.load(sys.stdin) if p["pool_name"] == sys.argv[1]][0] else 1)' "$P"; then
      cleared=$((60 + 5 * (k - 1))); break
    fi
    sleep 5
  done
  note creating_flag_cleared_after_s "$cleared"
  note mon_create_resends "$(grep -c "will instruct osd.$prim to create $T@" "$CEPH_BUILD/out/mon.a.log" || true)"
  note final "{\"pg\": $(pg_brief "$T"), \"history\": $(pg_history "$T")}"
  wait_clean 600 || log "not clean"
  g06_end_run "$(g06_check "$T")"
}

mkdir -p "$RESULTS/logs"
for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"seq\": \"$SEQ\", \"pgs\": $G06_PGS, \"objects\": $G06_COUNT}"
  rv_require_cluster
  "seq_$SEQ"
done

SCEN_FINISHED=1
python3 - "$RUNS_FILE" "$OUT" "$SCENARIO" "$TS" "$MODE" "$CEPH_GIT" "$SCEN_CMD" "$((SECONDS - SCEN_START))" \
         "$(cat "$CEPH_BUILD/bin/ceph-osd.build" 2>/dev/null)" "$SEQ" <<'EOF'
import json, sys
runs_file, out, scen, ts, mode, git, cmd, dur, marker, seq = sys.argv[1:11]
runs = [json.loads(l) for l in open(runs_file)]
d = [r["only_copy_destroyed"] for r in runs]
res = {"scenario": scen, "sequence": seq, "timestamp": ts, "mode": mode, "ceph_git": git,
       "osd_build_marker": marker, "command": cmd, "duration_s": int(dur),
       "summary": {"runs": len(runs), "runs_destroying_only_copy": sum(1 for x in d if x),
                   "only_copy_destroyed_per_run": d},
       "runs": runs}
json.dump(res, open(out, "w"), indent=1)
print(f"{scen} [{mode}]: {res['summary']} -> {out}", file=sys.stderr)
EOF
