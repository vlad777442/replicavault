#!/usr/bin/env bash
# o06 — allocator after a crash and a fill, with overwrite retention (CLAUDE.md
# Phase 3; OW_CRITERIA.md "Allocator" and Q3's o06 clause). Built like z01 and g07.
#
# Per run, on target OSD X (rotating over the OSDs), in pool o06-<ts> (32 PGs):
#  1. NOBJ objects (256 KiB .. 4 MiB, a few sparse) in PGs where X is the primary or
#     the retainer; the epoch-start manifest;
#  2. in one epoch, an overwrite workload (o06ops.py: write, zero, truncate) for
#     WORK_S seconds; SIGKILL X at a random point inside it; the workload goes on
#     against the two other replicas; restart X, whose log must show the onode-walk
#     allocation rebuild; wait clean (X recovers the objects it missed);
#     "landed mid-workload" (OW_CRITERIA.md): X's log shows at least one but not all of
#     the workload's retained txcs committed before the kill (ow build), and the
#     client had at least one op acknowledged before the kill and one after;
#  3. fill X through a size-1 pool upmapped to it (rados bench, FILL_GIB); on pgd/ow
#     a deleted pool is retired, so each X keeps one fill pool for the scenario;
#  4. stop X: free-dump, deep fsck, qfsck, o06check.py (no record extent of this pool
#     on the persisted free list), restart;
#  5. ow_evaluate: restore every touched object from the primary and the retainer;
#     Q3 here needs at least one of the two (X recovered: its chain restarted).
#
#   o06-alloc-crash.sh [--runs N]     (default 5)
source "$(dirname "$0")/ocommon.sh"
ow_init o06 --runs 5 "$@"
NOBJ=${O06_NOBJ:-24}
WORK_S=${O06_WORK_S:-40}
FILL_GIB=${O06_FILL_GIB:-8}
OBJ=$((4 * 1024 * 1024))
mapfile -t OSDS < <(osd_ids)
POOL=o06-$TS
ow_pool "$POOL" 32
PID=$(pool_id_of "$POOL"); PGN=$(pg_num_of "$POOL")
trap 'ceph osd unset noout >/dev/null 2>&1 || true
      [[ -n ${SCEN_FINISHED:-} || ! -s $RUNS_FILE ]] || cp "$RUNS_FILE" "${OUT%.json}.partial.jsonl"
      rv_rm_work "$WORK"' EXIT

osd_used() {
  ceph osd df -f json | python3 -c 'import json,sys
n=[x for x in json.load(sys.stdin)["nodes"] if x["id"]==int(sys.argv[1])][0]
print(n["kb_used"]*1024, n["kb"]*1024)' "$1"
}

for run in $(seq 1 "$RUNS"); do
  X=${OSDS[$(( (run - 1) % ${#OSDS[@]} ))]}
  ow_run_begin "$run" "{\"osd\": $X, \"objects\": $NOBJ, \"work_s\": $WORK_S, \"fill_gib\": $FILL_GIB}"
  # 1. objects in PGs where X is the primary or the retainer
  ow_holders "$POOL" "$RUN_DIR/holders.json"
  python3 - "$SCEN_DIR/.." "$RUN_DIR/holders.json" "$X" "$PID" "$PGN" "o06-r$run" "$NOBJ" > "$RUN_DIR/objs.txt" <<'EOF'
import json, sys
sys.path.insert(0, sys.argv[1])
import pgmap
h = json.load(open(sys.argv[2]))
x, pid, pgn, prefix, n = int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), sys.argv[6], int(sys.argv[7])
good = {pg for pg, v in h.items() if x in (v["primary"], v["retainer"])}
out, i = [], 0
while len(out) < n:
    name = "%s-%d" % (prefix, i)
    if pgmap.pg_of(pid, pgn, name) in good:
        out.append(name)
    i += 1
print("\n".join(out))
EOF
  # the sizes go in the run's notes: the Q2 bound under failures is one epoch-start
  # object size per promoted OSD (2026-11-25: the regression's o06 runs lacked them)
  sizes=$(python3 - "$CEPH_CONF" "$POOL" "$RUN_DIR/objs.txt" "$run" <<'EOF'
import json, os, random, sys
import rados
conf, pool, names, seed = sys.argv[1:5]
rng = random.Random(int(seed))
c = rados.Rados(conffile=conf); c.connect(); io = c.open_ioctx(pool)
sizes = {}
for i, n in enumerate(l.strip() for l in open(names) if l.strip()):
    size = rng.choice([256 << 10, 1 << 20, 3 << 20, 4 << 20])
    if i % 6 == 5:
        io.write(n, os.urandom(size // 4), 0)
        io.write(n, os.urandom(size // 4), size - size // 4)
    else:
        io.write_full(n, os.urandom(size))
    sizes[n] = size
io.close(); c.shutdown()
print(json.dumps(sizes))
EOF
) || die "o06 object writes failed"
  note sizes "$sizes"
  wait_clean 600 || die "not clean after the objects"
  # the whole pool: ow_evaluate diffs this against a whole-pool manifest after the
  # epoch, so earlier runs' objects must be in both (2026-11-11: with --names, runs
  # 2-5 counted run 1's objects as created in the epoch)
  ow_manifest "$POOL" "$RUN_DIR/m0.jsonl"
  ceph osd set noout >/dev/null
  E=$(ow_wait_boundary)
  note epoch "$E"

  # 2. workload; SIGKILL X inside it; restart X
  kill_off=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
  python3 "$SCEN_DIR/o06ops.py" "$CEPH_CONF" "$POOL" "$RUN_DIR/objs.txt" "$run" "$E" "$WORK_S" \
    "$RUN_DIR/ops.jsonl" > "$RUN_DIR/work.json" 2>"$RUN_DIR/work.err" &
  wpid=$!
  delay=$(python3 -c "import random; print(round(random.Random($run).uniform(3, $WORK_S - 10), 2))")
  t_start=$(date +%s.%N)
  sleep "$delay"
  t_kill=$(date +%s.%N)
  kill_osd "$X" KILL
  restart_osd "$X"
  for k in $(seq 1 60); do
    tail -c +"$((kill_off + 1))" "$CEPH_BUILD/out/osd.$X.log" | grep -q "Allocation Recovery was completed" && break
    sleep 1
  done
  wait "$wpid" || die "o06 workload failed: $(tail -3 "$RUN_DIR/work.err")"
  fit=true; ow_check_epoch "$E" || fit=false
  rebuild=$(tail -c +"$((kill_off + 1))" "$CEPH_BUILD/out/osd.$X.log" | python3 -c '
import json, sys
t = sys.stdin.read()
done = [l for l in t.splitlines() if "Allocation Recovery was completed" in l]
print(json.dumps({"full_recovery_from_onodes": "Run Full Recovery from ONodes" in t,
                  "completed": done[-1].split("read_allocation_from_drive_on_startup")[-1].strip()[:200] if done else None}))')
  note rebuild "$rebuild"
  # where the kill landed: client acks before/after it; X's retained txcs before it
  landed=$(python3 - "$RUN_DIR/ops.jsonl" "$t_kill" "$CEPH_BUILD/out/osd.$X.log" "$kill_off" "$POOL" "$PID" "$MODE" <<'EOF'
import json, re, sys
ops, tk, logf, off, pool, pid, mode = sys.argv[1], float(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6], sys.argv[7]
ts = [json.loads(l)["t"] for l in open(ops)]
before = sum(t < tk for t in ts)
f = open(logf, "rb"); f.seek(off)
data = f.read().decode(errors="replace")
# the restart's first line ("ceph version") splits the pre-kill log from the new one
cut = data.find("ceph version")
pre = data[:cut] if cut >= 0 else data
ret = len(re.findall(r"replicavault: retained pool=%s " % pid, pre))
print(json.dumps({"client_ops": len(ts), "client_acked_before_kill": before,
                  "client_mid": 0 < before < len(ts),
                  "x_retained_txcs_before_kill": ret,
                  # ow: X committed at least one retained txc and missed the ops after the kill
                  "landed_mid_workload": (ret > 0 if mode in ("ow", "rc") else before > 0) and before < len(ts)}))
EOF
)
  note landed "$landed"
  note kill_at_s "$(python3 -c "print(round($t_kill - $t_start, 2))")"
  ceph osd unset noout >/dev/null
  wait_clean 900 || log "not clean after X's restart"

  # 3. fill X
  FILL_POOL=owfill-$TS-osd$X
  if ! ceph osd pool ls | grep -qx "$FILL_POOL"; then
    ceph osd pool create "$FILL_POOL" 32 32 replicated --size 1 --yes-i-really-mean-it >/dev/null
    ceph osd pool set "$FILL_POOL" pg_autoscale_mode off >/dev/null
    ceph osd pool set "$FILL_POOL" min_size 1 >/dev/null
    ceph osd pool application enable "$FILL_POOL" rados >/dev/null
    fid=$(pool_id_of "$FILL_POOL")
    for s in $(seq 0 31); do ceph osd pg-upmap "$(printf '%d.%x' "$fid" "$s")" "$X" >/dev/null; done
    wait_clean 600 || die "fill pool not clean"
  fi
  read -r used total < <(osd_used "$X")
  nfill=$(( FILL_GIB * 1024 * 1024 * 1024 / OBJ ))
  t0=$SECONDS
  rados -p "$FILL_POOL" bench 36000 write -b "$OBJ" -t 16 --max-objects "$nfill" --no-cleanup \
    --run-name "r$run" > "$RUN_DIR/bench.txt" 2>&1 || die "fill bench failed"
  sleep 5
  read -r used2 total < <(osd_used "$X")
  note fill "{\"objects\": $nfill, \"seconds\": $((SECONDS - t0)), \"used_before\": $used, \"used_after\": $used2, \"total\": $total, \"pct_after\": $(( used2 * 100 / total ))}"

  # 4. offline allocator checks on X
  ceph osd set noout >/dev/null
  kill_osd "$X" TERM
  dev=$CEPH_BUILD/dev/osd$X
  "$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$dev" --command free-dump > "$RUN_DIR/free.txt" 2>"$RUN_DIR/free.err" \
    || die "free-dump failed on osd.$X"
  t0=$SECONDS
  "$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$dev" --command fsck --deep 1 > "$RUN_DIR/fsck-deep.txt" 2>&1 || true
  fsck_s=$((SECONDS - t0))
  "$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$dev" --command qfsck > "$RUN_DIR/qfsck.txt" 2>&1 || true
  chk=$(python3 "$SCEN_DIR/o06check.py" --osd "$X" --data-path "$dev" --cot "$COT" \
        --free-dump "$RUN_DIR/free.txt" --pool "$PID" 2>"$RUN_DIR/o06check.err") || true
  [[ -n $chk ]] || chk="{\"pass\": false, \"error\": $(python3 -c 'import json,sys; print(json.dumps(open(sys.argv[1]).read()[-2000:]))' "$RUN_DIR/o06check.err")}"
  restart_osd "$X"
  ceph osd unset noout >/dev/null
  wait_clean 900 || log "not clean after the allocator checks"
  alloc=$(python3 - "$RUN_DIR/fsck-deep.txt" "$RUN_DIR/qfsck.txt" "$chk" "$fsck_s" "$rebuild" "$MODE" <<'EOF'
import json, sys
fsck, qfsck, chk, fsck_s, rebuild, mode = sys.argv[1:7]
ft, qt = open(fsck).read(), open(qfsck).read()
chk, rebuild = json.loads(chk), json.loads(rebuild)
r = {"fsck_deep": {"pass": "fsck success" in ft, "seconds": int(fsck_s), "tail": ft[-600:]},
     "qfsck": {"pass": "qfsck success" in qt, "tail": qt[-600:]},
     "free_list": chk,
     "rebuild": {"pass": bool(rebuild["full_recovery_from_onodes"] and rebuild["completed"]), **rebuild}}
if mode in ("ow", "rc"):
    r["records_on_x"] = {"pass": chk.get("records", 0) > 0, "records": chk.get("records", 0)}
r["pass"] = all(v.get("pass") for v in r.values())
print(json.dumps(r))
EOF
)

  # 5. restore from every OSD, Q3 at least one of primary and retainer
  ow_evaluate "$POOL" "$E" "$RUN_DIR/m0.jsonl" "$RUN_DIR/ops.jsonl" e1
  ow_run_end "{\"epoch_fit\": $fit, \"alloc\": $alloc, \"work\": $(cat "$RUN_DIR/work.json")}" one
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]
r["pass"] = r["pass"] and r["alloc"]["pass"]
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
EOF
  tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; r=json.load(sys.stdin); a=r["alloc"]
print("o06 run %d osd.%s: %s  fsck=%s qfsck=%s rebuild=%s overlap=%d records_on_x=%s landed=%s" % (
  r["run"], r["params"]["osd"], "PASS" if r["pass"] else "FAIL", a["fsck_deep"]["pass"], a["qfsck"]["pass"],
  a["rebuild"]["pass"], len(a["free_list"].get("free_overlap", [])), a["free_list"].get("records"),
  r["notes"]["landed"]["landed_mid_workload"]))' >&2
  # as z01: a missing or corrupt record, an fsck error or a free-list overlap is a STOP
  [[ $(tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["alloc"]["pass"])') == True ]] \
    || { log "o06: STOP condition in run $run"; break; }
done
log "fill pools left: $(ceph osd pool ls | grep "^owfill-$TS-" | paste -sd' '); delete them under the vanilla build"
ow_finish
