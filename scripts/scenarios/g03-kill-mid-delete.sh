#!/usr/bin/env bash
# g03 — OSD kills mid-deletion (PGD_CRITERIA.md: >= 10 runs, >= 5 landed
# mid-deletion; every run records where its kill landed). Vanilla first, then pgd.
#
# Retirement is fast (no object is removed), so the window is short; the pool has
# many small objects to widen it, and the kill delay is scaled to the measured
# deletion window:
#  run 0 (calibration, not counted): delete a pool with no kill and measure, per
#        OSD, the time from `pool rm` to its first and last "retired" line
#        (vanilla: to its num_pgs drop);
#  runs 1..N, target X rotating over the OSDs:
#   1. pool of G03_COUNT small objects (32 PGs), holders while clean; noout;
#   2. `pool rm`, SIGKILL X after a delay drawn uniformly from the calibrated
#      window of X (re-estimated from the other OSDs as runs go);
#   3. with X stopped, scan X's collections of the pool from disk: retired /
#      unretired / absent per PG. Landed mid-deletion = at least one but not all
#      of X's PGs retired (pgd); vanilla: some but not all removed;
#   4. pgd, landed runs with G03_LOOPB=1 (every other one): set the "_remove" flag
#      on one unretired PG of X with ceph-objectstore-tool, as a crash inside
#      `ceph-objectstore-tool --op remove` would leave it (fault injection), so
#      that X's restart goes through Loop B (load_pgs -> recursive_remove_collection);
#   5. restart X, wait until it has dropped the pool's PGs; unset noout;
#   6. scan every OSD and check as g01 step 4.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RUNS=10
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init g03-kill-mid-delete "$@"
CHECK=$(g_check_mode)
COUNT=${G03_COUNT:-6000}
LOOPB=${G03_LOOPB:-1}
TRIGGER=${G03_TRIGGER:-time}   # time | log (pgd only: kill relative to X's first retired line)
[[ $TRIGGER == time || $CHECK == retire ]] || die "G03_TRIGGER=log needs the pgd build"
mapfile -t OSDS < <(osd_ids)
COT=$CEPH_BUILD/bin/ceph-objectstore-tool
WIN=$WORK/windows.jsonl   # per OSD per run: {"osd", "first", "last"} seconds after rm
: > "$WIN"

# per-OSD deletion window of this run, from its log lines (pgd) or num_pgs polling (vanilla)
record_windows() {  # record_windows POOL_ID RM_AT EXCLUDE_OSD
  g_retired_lines "$1" | python3 -c '
import datetime, json, sys
rm, excl = float(sys.argv[1]), sys.argv[2]
for osd, ls in json.load(sys.stdin).items():
    if osd == excl or not ls:
        continue
    ts = [datetime.datetime.fromisoformat(l[0]).timestamp() - rm for l in ls]
    print(json.dumps({"osd": osd, "first": min(ts), "last": max(ts), "pgs": len(ls)}))' "$2" "$3" >> "$WIN"
}

pick_delay() {  # pick_delay OSD -> seconds after rm, uniform in the median window seen so far
  python3 -c '
import json, random, statistics, sys
w = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
mine = [x for x in w if x["osd"] == sys.argv[2]] or w
if not mine:
    print(0.3); sys.exit()
f = statistics.median(x["first"] for x in mine); l = statistics.median(x["last"] for x in mine)
print(round(random.uniform(max(0.0, f), max(f, l)), 3))' "$WIN" "$1"
}

one_pool() {  # one_pool RUN -> sets P PID PGIDS and the holder/client files
  P=g03-$TS-r$1
  g_create_pool "$P"
  PID=$(pool_id_of "$P")
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$COUNT" --seed "$((300 + $1))" --small-only \
    --out "$WORK/client-$1.jsonl" || die "write failed"
  wait_clean 600 || die "not clean after write"
  g_snapshot_holders "$P" "$WORK/holders-$1.json"
  PGIDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))))' "$WORK/holders-$1.json")
}

# calibration (vanilla: windows from num_pgs polling are not logged; use g_delete_pool's wall time)
log "g03 calibration: delete a pool of $COUNT objects without a kill"
RUN=0; : > "$WORK/offsets-0.json"
run_begin 0 '{"calibration": true}'
one_pool 0
cal=$(g_delete_pool "$P" "$WORK/holders-0.json")
rm_at=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["rm_at"])' "$cal")
record_windows "$PID" "$rm_at" none
if [[ $CHECK == remove ]]; then
  python3 -c 'import json,sys
s = json.loads(sys.argv[2])["seconds"]
for o in sys.argv[3:]: print(json.dumps({"osd": o, "first": 0.0, "last": s}))' x "$cal" "${OSDS[@]}" >> "$WIN"
fi
CALIBRATION=$(python3 -c 'import json,sys; print(json.dumps({"delete": json.loads(sys.argv[1]), "windows": [json.loads(l) for l in open(sys.argv[2])]}))' "$cal" "$WIN")
log "calibration: $(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print("delete %.2fs; windows %s" % (d["delete"]["seconds"], [(w["osd"], round(w["first"],2), round(w["last"],2)) for w in d["windows"]]))' "$CALIBRATION")"
: > "$RUNS_FILE"

for run in $(seq 1 "$RUNS"); do
  X=${OSDS[$(( (run - 1) % ${#OSDS[@]} ))]}
  delay=$(pick_delay "$X")
  run_begin "$run" "{\"objects\": $COUNT, \"kill_osd\": $X, \"kill_delay_s\": $delay, \"trigger\": \"$TRIGGER\", \"check\": \"$CHECK\"}"
  one_pool "$run"
  xpgs=$(python3 -c 'import json,sys; print(sum(int(sys.argv[2]) in a for a in json.load(open(sys.argv[1])).values()))' \
         "$WORK/holders-$run.json" "$X")
  exp=$(g_expected_pgs "$WORK/holders-$run.json")
  xexp=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$exp" "$X")
  ceph osd set noout >/dev/null
  xpid=$(osd_pid "$X")
  xoff0=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")

  # 2. delete, kill X after the delay
  t0=$(date +%s.%N)
  ceph osd pool rm "$P" "$P" --yes-i-really-really-mean-it >/dev/null || die "pool rm"
  if [[ $TRIGGER == log ]]; then
    # wait for X's first retired line of this pool, then a delay uniform in the
    # first 3/4 of X's median retire burst (time-based delays miss the burst:
    # its start varies by seconds between runs)
    delay=$(python3 - "$CEPH_BUILD/out/osd.$X.log" "$xoff0" "$PID" "$WIN" "$X" "$t0" <<'EOF'
import json, random, statistics, sys, time
path, off, pid, win, x, t0 = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], float(sys.argv[6])
w = [json.loads(l) for l in open(win) if l.strip()]
mine = [v for v in w if v["osd"] == x] or w
burst = statistics.median(v["last"] - v["first"] for v in mine) if mine else 2.0
pat = ("replicavault: retired pool=%s " % pid).encode()
f = open(path, "rb"); f.seek(off); buf = b""
while time.time() - t0 < 120:
    buf += f.read()
    if pat in buf:
        break
    buf = buf[-4096:]
    time.sleep(0.005)
time.sleep(random.uniform(0, 0.75 * burst))
print(round(time.time() - t0, 3))
EOF
)
  else
    python3 -c 'import sys,time; t=float(sys.argv[1])+float(sys.argv[2]); time.sleep(max(0, t-time.time()))' "$t0" "$delay"
  fi
  kill -KILL "$xpid"
  tk=$(date +%s.%N)
  for k in $(seq 1 60); do kill -0 "$xpid" 2>/dev/null || break; sleep 0.2; done
  note kill "{\"at_s\": $(python3 -c 'import sys; print(round(float(sys.argv[2])-float(sys.argv[1]),3))' "$t0" "$tk")}"

  # 3. where did the kill land? X's disk
  python3 "$SCEN_DIR/../vault-scan.py" "$COT" "$CEPH_BUILD/dev/osd$X" "$X" "$WORK/mntk$X" --retired-only \
    --sample 0 --pgids "$PGIDS" > "$WORK/xscan-$run.jsonl" || log "scan of killed osd.$X failed"
  landing=$(python3 - "$WORK/xscan-$run.jsonl" "$xpgs" "$CHECK" <<'EOF'
import json, sys
rs = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
n = int(sys.argv[2])
ret = sorted(r["pgid"] for r in rs if r.get("kind") == "retired_collection")
unret = sorted(r["pgid"] for r in rs if r.get("kind") == "pg_collection")
done = len(ret) if sys.argv[3] == "retire" else n - len(unret)   # vanilla: removed = gone
print(json.dumps({"x_pgs": n, "retired_at_kill": len(ret), "unretired_at_kill": len(unret),
                  "done_at_kill": done, "landed_mid_deletion": 0 < done < n,
                  "where": "before" if done == 0 else ("after" if done >= n else "mid"),
                  "unretired_pgids": unret}))
EOF
)
  note landing "$landing"

  # 4. Loop B fault injection
  loopb='{"injected": false}'
  if [[ $CHECK == retire && $LOOPB == 1 ]] && python3 -c 'import json,sys; d=json.loads(sys.argv[1]); sys.exit(0 if d["landed_mid_deletion"] else 1)' "$landing" \
     && (( $(grep -c '"injected": true' "$RUNS_FILE" 2>/dev/null || true) * 2 <= run )); then
    pg=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["unretired_pgids"][0])' "$landing")
    spec=$(python3 -c 'import json,sys
pg = sys.argv[1]; pool, ps = pg.split(".")
print(json.dumps([pg, {"oid": "", "key": "", "snapid": -2, "hash": int(ps, 16), "max": 0, "pool": int(pool), "namespace": ""}]))' "$pg")
    printf '\001' > "$WORK/flag"
    if "$COT" --data-path "$CEPH_BUILD/dev/osd$X" --pgid "$pg" "$spec" set-omap _remove "$WORK/flag" > "$WORK/cot-$run.txt" 2>&1; then
      loopb="{\"injected\": true, \"pgid\": \"$pg\"}"
    else
      loopb="{\"injected\": false, \"error\": $(python3 -c 'import json,sys; print(json.dumps(open(sys.argv[1]).read()[-500:]))' "$WORK/cot-$run.txt")}"
    fi
  fi
  note loopb "$loopb"

  # 5. restart X
  xoff=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
  restart_osd "$X"
  g_wait_pgs "{\"$X\": $xexp}" 900 && xdone=true || xdone=false
  g_wait_pgs "$exp" 900 || true
  xlog=$(tail -c +"$((xoff + 1))" "$CEPH_BUILD/out/osd.$X.log" | python3 -c '
import json, re, sys
t = sys.stdin.read().splitlines()
r = [l for l in t if "replicavault: retired pool=" + sys.argv[1] + " " in l]
print(json.dumps({"retired_lines_after_restart": len(r),
                  "loops": sorted({re.search(r"loop=(\w)", l).group(1) for l in r}),
                  "loop_b_lines": [l.split("replicavault: ")[-1] for l in r if "loop=B" in l][:3]}))' "$PID")
  note x_after_restart "{\"done\": $xdone, \"log\": $xlog}"
  ceph osd unset noout >/dev/null
  wait_clean 900 || true
  record_windows "$PID" "$t0" "$X"

  # 6. scan and check
  g_scan_all "$PGIDS" "$WORK/scan-$run.jsonl"
  chk=$(python3 "$GPOOL" check --client "$WORK/client-$run.jsonl" --scan "$WORK/scan-$run.jsonl" \
          --holders "$WORK/holders-$run.json" --pool-id "$PID" --pool-name "$P" --mode "$CHECK") || true
  [[ -n $chk ]] || chk='{"pass": false, "error": "check produced no output"}'
  lb=$(python3 -c 'import json,sys
i, c, x = json.loads(sys.argv[1]), json.loads(sys.argv[2]), json.loads(sys.argv[3])
if not i["injected"]:
    print(json.dumps({"pass": None})); sys.exit()
print(json.dumps({"pass": c.get("retired_loops", {}).get("B", 0) >= 1 and any(i["pgid"] + " " in l for l in x["log"]["loop_b_lines"]),
                  "pgid": i["pgid"], "retired_loops": c.get("retired_loops")}))' "$loopb" "$chk" "{\"log\": $xlog}")

  run_end "{\"g03\": {\"check\": $chk, \"landing\": $landing, \"loopb\": $lb, \"calibration\": $( (( run == 1 )) && echo "$CALIBRATION" || echo null)}}"
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]; g = r["g03"]
r["pass"] = r["pass"] and g["check"]["pass"] and g["loopb"]["pass"] in (True, None) and r["notes"]["x_after_restart"]["done"]
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
c, l = g["check"], g["landing"]
print("g03 run %d kill osd.%s at %.3fs: %s  landed=%s (%s/%s done) check=%s (missing %s, mismatch %s) loopB=%s" % (
  r["run"], r["params"]["kill_osd"], r["notes"]["kill"]["at_s"], "PASS" if r["pass"] else "FAIL",
  l["where"], l["done_at_kill"], l["x_pgs"], c["pass"], c.get("n_missing"), c.get("n_mismatch"), g["loopb"].get("pass")), file=sys.stderr)
EOF
  [[ $(tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["g03"]["check"]["pass"])') == True ]] \
    || { log "g03: an object lacks an intact entry in run $run: STOP"; break; }
done
python3 -c 'import json,sys
rs = [json.loads(l) for l in open(sys.argv[1])]
print("g03 landed mid-deletion: %d of %d runs" % (sum(r["g03"]["landing"]["landed_mid_deletion"] for r in rs), len(rs)))' "$RUNS_FILE" >&2
scenario_finish
