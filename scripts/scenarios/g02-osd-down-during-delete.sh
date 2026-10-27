#!/usr/bin/env bash
# g02 — an OSD down during the pool deletion, started afterwards (the boot path).
# Vanilla first, then pgd.
#
# Per run, target X rotates over the OSDs:
#  1. as g01 step 1 (G02_COUNT objects), record holders while clean;
#  2. noout; stop X (SIGTERM); wait until the pool's PGs are active without it;
#  3. delete the pool; wait until every up OSD has dropped its PGs (timed);
#  4. restart X. It loads its PGs of the pool with the map it last had (pool
#     present), learns of the deletion from the maps it missed, and runs the
#     removal: pgd retires (log must show X's "retired" lines, loop A or B);
#     wait until X has dropped them too;
#  5. restart every OSD once; check stay-put as g01 step 3;
#  6. scan every OSD; check as g01 step 4, with X among the holders.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RUNS=3
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init g02-osd-down-during-delete "$@"
CHECK=$(g_check_mode)
COUNT=${G02_COUNT:-1500}
BASE_HEALTH=$(g_health_codes)
mapfile -t OSDS < <(osd_ids)

for run in $(seq 1 "$RUNS"); do
  X=${OSDS[$(( (run - 1) % ${#OSDS[@]} ))]}
  run_begin "$run" "{\"objects\": $COUNT, \"pgs\": $G_PGS, \"down_osd\": $X, \"check\": \"$CHECK\"}"
  P=g02-$TS-r$run
  g_create_pool "$P"
  PID=$(pool_id_of "$P")
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$COUNT" --seed "$((100 + run))" \
    --out "$WORK/client-$run.jsonl" || die "write failed"
  wait_clean 600 || die "not clean after write"
  g_snapshot_holders "$P" "$WORK/holders-$run.json"
  PGIDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))))' "$WORK/holders-$run.json")
  xpgs=$(python3 -c 'import json,sys; print(sum(int(sys.argv[2]) in a for a in json.load(open(sys.argv[1])).values()))' \
         "$WORK/holders-$run.json" "$X")
  note x_holds_pgs "$xpgs"

  # 2. X down
  ceph osd set noout >/dev/null
  xexp_before=$(osd_num_pgs "$X")
  kill_osd "$X" TERM
  RV_ALLOW_DOWN=1 wait_clean 30 >/dev/null 2>&1 || true   # degraded, never clean: just settle
  for k in $(seq 1 60); do
    ceph pg ls-by-pool "$P" -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d)
sys.exit(0 if all(p["state"].startswith("active") for p in d) else 1)' && break
    sleep 1
  done
  epoch_down=$(ceph osd dump -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["epoch"])')

  # 3. delete with X down: the up OSDs finish
  del=$(g_delete_pool "$P" "$WORK/holders-$run.json")
  note delete "$del"
  epoch_rm=$(ceph osd dump -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["epoch"])')
  note epochs "{\"x_down_at\": $epoch_down, \"after_rm\": $epoch_rm}"

  # 4. X starts afterwards
  xoff=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
  restart_osd "$X"
  xexp=$((xexp_before - xpgs))
  t0=$SECONDS
  g_wait_pgs "{\"$X\": $xexp}" 900 && xdone=true || xdone=false
  xlog=$(tail -c +"$((xoff + 1))" "$CEPH_BUILD/out/osd.$X.log" | python3 -c '
import json, re, sys
t = sys.stdin.read()
r = [l for l in t.splitlines() if "replicavault: retired pool=" + sys.argv[1] + " " in l]
print(json.dumps({"retired_lines": len(r),
                  "loops": sorted({re.search(r"loop=(\w)", l).group(1) for l in r}),
                  "load_pgs_opened": [l.split("load_pgs ")[-1] for l in t.splitlines() if "load_pgs opened" in l][:1]}))' "$PID")
  note x_after_start "{\"done\": $xdone, \"seconds\": $((SECONDS - t0)), \"log\": $xlog}"
  ceph osd unset noout >/dev/null
  wait_clean 900 || true
  note retired_lines "$(g_retired_lines "$PID")"

  # 5. stay put
  g_restart_all
  exp=$(python3 -c 'import json,sys
e = json.loads(sys.argv[1])["expected_num_pgs"]; e[sys.argv[2]] = int(sys.argv[3]); print(json.dumps(e))' "$del" "$X" "$xexp")
  g_wait_pgs "$exp" 120 && pgs_ok=true || pgs_ok=false
  listed=$(g_pool_pgs_listed "$PID")
  health=$(g_health_codes)
  stay=$(python3 -c 'import json,sys
base, now = set(json.loads(sys.argv[1])), json.loads(sys.argv[2])
new = sorted(set(now) - base)
print(json.dumps({"pass": sys.argv[3] == "true" and sys.argv[4] == "0" and not new,
                  "num_pgs_as_without_pool": sys.argv[3] == "true", "pool_pgs_listed": int(sys.argv[4]),
                  "health_checks": now, "new_health_checks": new}))' "$BASE_HEALTH" "$health" "$pgs_ok" "$listed")
  note stay_put "$stay"

  # 6. scan and check
  g_scan_all "$PGIDS" "$WORK/scan-$run.jsonl"
  chk=$(python3 "$GPOOL" check --client "$WORK/client-$run.jsonl" --scan "$WORK/scan-$run.jsonl" \
          --holders "$WORK/holders-$run.json" --pool-id "$PID" --pool-name "$P" --mode "$CHECK") || true
  [[ -n $chk ]] || chk='{"pass": false, "error": "check produced no output"}'
  xchk=$(python3 -c 'import json,sys
c = json.loads(sys.argv[1]); x = int(sys.argv[2]); n = int(sys.argv[3]); l = json.loads(sys.argv[4])
if c["mode"] == "remove":
    print(json.dumps({"pass": True})); sys.exit()
print(json.dumps({"pass": l["retired_lines"] == n and not any(m[0] == x for m in c.get("missing_collections", [])),
                  "x_retired_lines": l["retired_lines"], "x_pgs": n}))' "$chk" "$X" "$xpgs" "$xlog")

  run_end "{\"g02\": {\"check\": $chk, \"x\": $xchk, \"stay_put\": $stay}}"
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]; g = r["g02"]
r["pass"] = r["pass"] and g["check"]["pass"] and g["x"]["pass"] and g["stay_put"]["pass"] \
    and r["notes"]["x_after_start"]["done"]
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
c = g["check"]
print("g02 run %d osd.%s down: %s  check=%s (holder_pgs %s, retired %s, missing %s, mismatch %s) x=%s stay_put=%s" % (
  r["run"], r["params"]["down_osd"], "PASS" if r["pass"] else "FAIL", c["pass"], c.get("holder_pgs"),
  c.get("retired_collections"), c.get("n_missing"), c.get("n_mismatch"), g["x"], g["stay_put"]["pass"]), file=sys.stderr)
EOF
  [[ $(tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["g02"]["check"]["pass"])') == True ]] \
    || { log "g02: an object lacks an intact entry in run $run: STOP"; break; }
done
scenario_finish
