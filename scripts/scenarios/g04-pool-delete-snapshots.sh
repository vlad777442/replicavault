#!/usr/bin/env bash
# g04 — pool deletion with snapshots: clone families and shared blobs in the PGs.
# Vanilla first, then pgd.
#
# Per run:
#  1. pool of G04_COUNT objects (sizes up to 4 MiB, xattrs, omap); then
#     G04_SNAPS times: pool snapshot, then a partial in-place overwrite of
#     G04_OVERWRITE of the objects (clones share every untouched blob with the
#     head). The client records each object's content at every snapshot and now;
#  2. delete the pool with its snapshots live (timed);
#  3. restart every OSD once; scan every OSD; check: on every holder, every
#     content any snapshot or the head referenced is present in the retired
#     collection (a clone or the head of that name), with equal data, xattrs and
#     omap digests; count clones found;
#  4. run_end.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RUNS=3
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init g04-pool-delete-snapshots "$@"
CHECK=$(g_check_mode)
COUNT=${G04_COUNT:-600}
SNAPS=${G04_SNAPS:-3}
OVER=${G04_OVERWRITE:-0.25}
BASE_HEALTH=$(g_health_codes)

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"objects\": $COUNT, \"snapshots\": $SNAPS, \"overwrite\": $OVER, \"check\": \"$CHECK\"}"
  P=g04-$TS-r$run
  g_create_pool "$P"
  PID=$(pool_id_of "$P")
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$COUNT" --seed "$((400 + run))" --max-size $((4 << 20)) \
    --snapshots "$SNAPS" --overwrite "$OVER" --out "$WORK/client-$run.jsonl" || die "write failed"
  wait_clean 600 || die "not clean after write"
  g_snapshot_holders "$P" "$WORK/holders-$run.json"
  PGIDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))))' "$WORK/holders-$run.json")
  note pool_stats "$(ceph df detail -f json | python3 -c 'import json,sys
p = [x for x in json.load(sys.stdin)["pools"] if x["name"] == sys.argv[1]][0]["stats"]
print(json.dumps({k: p.get(k) for k in ("objects", "stored", "bytes_used")}))' "$P")"

  del=$(g_delete_pool "$P" "$WORK/holders-$run.json")
  note delete "$del"
  note retired_lines "$(g_retired_lines "$PID")"

  g_restart_all
  exp=$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])["expected_num_pgs"]))' "$del")
  g_wait_pgs "$exp" 120 && pgs_ok=true || pgs_ok=false
  listed=$(g_pool_pgs_listed "$PID")
  health=$(g_health_codes)
  stay=$(python3 -c 'import json,sys
base, now = set(json.loads(sys.argv[1])), json.loads(sys.argv[2])
new = sorted(set(now) - base)
print(json.dumps({"pass": sys.argv[3] == "true" and sys.argv[4] == "0" and not new,
                  "pool_pgs_listed": int(sys.argv[4]), "new_health_checks": new}))' "$BASE_HEALTH" "$health" "$pgs_ok" "$listed")

  g_scan_all "$PGIDS" "$WORK/scan-$run.jsonl"
  chk=$(python3 "$GPOOL" check --client "$WORK/client-$run.jsonl" --scan "$WORK/scan-$run.jsonl" \
          --holders "$WORK/holders-$run.json" --pool-id "$PID" --pool-name "$P" --mode "$CHECK") || true
  [[ -n $chk ]] || chk='{"pass": false, "error": "check produced no output"}'
  clones=$(python3 -c 'import json,sys
rs = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
o = [r for r in rs if r.get("kind") == "retired_object"]
print(json.dumps({"retired_objects": len(o), "clones": sum(r["snap"] != "head" for r in o)}))' "$WORK/scan-$run.jsonl")

  run_end "{\"g04\": {\"check\": $chk, \"clones\": $clones, \"stay_put\": $stay}}"
  python3 - "$RUNS_FILE" "$CHECK" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]; g = r["g04"]
# on pgd, a run without clones tests nothing
r["pass"] = r["pass"] and g["check"]["pass"] and g["stay_put"]["pass"] and \
    (sys.argv[2] == "remove" or g["clones"]["clones"] > 0)
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
c = g["check"]
print("g04 run %d: %s  check=%s (versions %s, missing %s, mismatch %s) clones=%s stay_put=%s delete=%ss" % (
  r["run"], "PASS" if r["pass"] else "FAIL", c["pass"], c.get("versions"), c.get("n_missing"),
  c.get("n_mismatch"), g["clones"], g["stay_put"]["pass"], r["notes"]["delete"]["seconds"]), file=sys.stderr)
EOF
  [[ $(tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["g04"]["check"]["pass"])') == True ]] \
    || { log "g04: an object lacks an intact entry in run $run: STOP"; break; }
done
scenario_finish
