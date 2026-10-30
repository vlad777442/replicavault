#!/usr/bin/env bash
# g05 — pool deletion at scale (PGD_CRITERIA.md, report only): deletion wall time and
# RocksDB growth, vanilla against pgd.
#
#   g05-scale.sh [--runs N]
#
# Each run: pool g05-<ts>-r<run> (G05_PGS PGs, size 3) with G05_COUNT 4 KiB objects
# (every 100th with 16 omap keys) and G05_LARGE 16 MiB objects (g05write.py; contents
# derived from the name). RocksDB size per OSD (bluefs db_used_bytes + slow_used_bytes,
# after `ceph tell osd.N compact`) and `ceph osd df` used bytes are recorded: before the
# write, after it, right after the deletion, and after the deletion plus compaction.
# Deletion wall time: `pool rm` until every up OSD has dropped the pool's PGs
# (g_delete_pool, as g01). Check: every OSD stopped in turn, its collections of the pool
# scanned (vault-scan.py --retired-only --pg-objects --sample G05_SAMPLE per collection):
# pgd every holder retired every PG, object counts 3 x objects, sampled contents match;
# vanilla no collection left. Debug build on one host: timings are indicative only.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
RUNS=1
scenario_init g05-scale "$@"
G05_PGS=${G05_PGS:-64}
G05_COUNT=${G05_COUNT:-100000}
G05_LARGE=${G05_LARGE:-32}
G05_SAMPLE=${G05_SAMPLE:-3}
CMODE=$(g_check_mode)
W=$SCEN_DIR/g05write.py

# db_sizes [compact] -> {osd: {"db": bytes, "slow": bytes, "used_kb": kb}}
db_sizes() {
  local n res="{" df
  if [[ ${1:-} == compact ]]; then
    for n in $(osd_ids); do ceph tell "osd.$n" compact >/dev/null 2>&1 || log "compact osd.$n failed"; done
  fi
  df=$(ceph osd df -f json)
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" perf dump bluefs 2>/dev/null | python3 -c 'import json,sys
b = json.load(sys.stdin)["bluefs"]
d = json.loads(sys.argv[1])
print(json.dumps({"db": b["db_used_bytes"], "slow": b["slow_used_bytes"],
                  "used_kb": [x["kb_used"] for x in d["nodes"] if x["id"] == int(sys.argv[2])][0]}))' "$df" "$n"),"
  done
  echo "${res%,}}"
}

mkdir -p "$RESULTS/logs"
for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"pgs\": $G05_PGS, \"small\": $G05_COUNT, \"large\": $G05_LARGE}"
  rv_require_cluster
  P=g05-$TS-r$run
  g_create_pool "$P" "$G05_PGS"
  ceph osd pool set "$P" size 3 >/dev/null
  ceph osd pool set "$P" min_size 2 >/dev/null
  wait_clean 600 || die "$P not clean"
  PID=$(pool_id_of "$P")
  note db_before "$(db_sizes compact)"
  wr=$(python3 "$W" write --pool "$P" --count "$G05_COUNT" --large "$G05_LARGE") || die "write: $wr"
  note write "$wr"
  wait_clean 1800 || die "$P not clean after write"
  note db_after_write "$(db_sizes compact)"
  g_snapshot_holders "$P" "$WORK/holders-$run.json"
  PGIDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))))' "$WORK/holders-$run.json")
  del=$(g_delete_pool "$P" "$WORK/holders-$run.json")
  note delete "$del"
  log "run $run: deletion $(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["seconds"])' "$del") s"
  note db_after_delete "$(db_sizes)"
  note db_after_delete_compact "$(db_sizes compact)"
  [[ $CMODE == retire ]] && note retired_lines_per_osd "$(g_retired_lines "$PID" | python3 -c 'import json,sys
d = json.load(sys.stdin)
print(json.dumps({o: {"pgs": len(v), "objects": sum(x[3] for x in v), "first": min(x[0] for x in v), "last": max(x[0] for x in v)} for o, v in d.items()}))')"
  : > "$WORK/scan-$run.jsonl"
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    osd_pid "$n" >/dev/null || continue
    kill_osd "$n" TERM >/dev/null 2>&1
    python3 "$SCEN_DIR/../vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" \
      "$n" "$WORK/mnt$n" --retired-only --pg-objects --pgids "$PGIDS" --sample "$G05_SAMPLE" \
      >> "$WORK/scan-$run.jsonl" || log "scan of osd.$n failed"
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart after scan"
  done
  ceph osd unset noout >/dev/null
  wait_clean 900 || log "not clean after scan"
  grep -v '"kind": "retired_object"' "$WORK/scan-$run.jsonl" > "$RESULTS/logs/g05-$TS-r$run-collections.jsonl" || true
  chk=$(python3 "$W" check --scan "$WORK/scan-$run.jsonl" --pool-id "$PID" --count "$G05_COUNT" \
          --large "$G05_LARGE" --holders "$WORK/holders-$run.json" --mode "$CMODE") || true
  [[ -n $chk ]] || chk='{"pass": false, "error": "checker failed"}'
  printf '%s' "$chk" > "$WORK/check-$run.json"
  python3 - "$RUNS_FILE" "$run" "$RUN_NOTES" "$WORK/check-$run.json" "$((SECONDS - RUN_START))" "$(g_health_codes)" <<'EOF'
import json, sys
runs_file, run, notes_file, check, dur, health = sys.argv[1:7]
notes = {}
for l in open(notes_file):
    notes.update(json.loads(l))
check = json.load(open(check))
def tot(k, f):
    return sum(v[f] for v in notes[k].values())
growth = {k: {"db_bytes": tot(k, "db") + tot(k, "slow") - tot("db_before", "db") - tot("db_before", "slow"),
              "used_kb": tot(k, "used_kb") - tot("db_before", "used_kb")}
          for k in ("db_after_write", "db_after_delete", "db_after_delete_compact")}
rec = {"run": int(run), "notes": notes, "check": check, "duration_s": int(dur),
       "deletion_s": notes["delete"]["seconds"], "growth_vs_before": growth,
       "health_after": json.loads(health), "pass": check.get("pass")}
open(runs_file, "a").write(json.dumps(rec) + "\n")
print("run %s: pass=%s deletion %.1f s, DB growth after delete+compact %.1f MiB (after write %.1f MiB)" % (
    run, rec["pass"], rec["deletion_s"], growth["db_after_delete_compact"]["db_bytes"] / 2**20,
    growth["db_after_write"]["db_bytes"] / 2**20), file=sys.stderr)
EOF
done

SCEN_FINISHED=1
python3 - "$RUNS_FILE" "$OUT" "$SCENARIO" "$TS" "$MODE" "$CEPH_GIT" "$SCEN_CMD" "$((SECONDS - SCEN_START))" \
         "$(cat "$CEPH_BUILD/bin/ceph-osd.build" 2>/dev/null)" <<'EOF'
import json, sys
runs_file, out, scen, ts, mode, git, cmd, dur, marker = sys.argv[1:10]
runs = [json.loads(l) for l in open(runs_file)]
res = {"scenario": scen, "timestamp": ts, "mode": mode, "ceph_git": git, "osd_build_marker": marker,
       "command": cmd, "duration_s": int(dur),
       "summary": {"runs": len(runs), "passed": sum(1 for r in runs if r["pass"]),
                   "deletion_s": [r["deletion_s"] for r in runs],
                   "db_growth_after_delete_compact_bytes": [r["growth_vs_before"]["db_after_delete_compact"]["db_bytes"] for r in runs],
                   "db_growth_after_write_bytes": [r["growth_vs_before"]["db_after_write"]["db_bytes"] for r in runs]},
       "runs": runs}
json.dump(res, open(out, "w"), indent=1)
print(f"{scen} [{mode}]: {res['summary']} -> {out}", file=sys.stderr)
EOF
