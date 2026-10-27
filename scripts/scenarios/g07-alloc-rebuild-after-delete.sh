#!/usr/bin/env bash
# g07 — allocator rebuild after pool deletion (PGD_CRITERIA.md: >= 10 runs), built
# like z01. Vanilla first (vault checks skipped), then pgd.
#
# Per run, target X rotating over the OSDs:
#  1. pool of G07_COUNT objects (4 KiB-16 MiB, xattrs, omap), holders while clean;
#     delete it and wait until every OSD has dropped its PGs;
#  2. SIGKILL X, restart it; its log must show the onode-walk allocation rebuild;
#  3. fill X: write G07_FILL_GIB through a size-1 pool whose PGs are all upmapped
#     to X (to ~G07_FULL_PCT % of X in the runs G07_FULL_RUNS). There is no
#     reclaimer and pgd retires a deleted fill pool, so each X keeps one fill pool
#     for the whole scenario and later runs overwrite the same object names: every
#     overwrite frees the old blocks and allocates new ones, which is what the check
#     needs (a block wrongly marked free would be handed out and overwritten);
#  4. stop X: free-dump, deep fsck, qfsck; g07check.py: no extent of any object in
#     X's retired collections of every pool g07 has deleted so far is on the
#     persisted free list; vault-scan + gpool check: every such object on X still
#     matches the client-side digests; restart X;
#  5. run_end.
# The fill pools are left at the end; on pgd delete them only after switching to the
# vanilla build (or they are retired too). A failed check is a STOP.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RUNS=10
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init g07-alloc-rebuild-after-delete "$@"
CHECK=$(g_check_mode)
COUNT=${G07_COUNT:-150}
FILL_GIB=${G07_FILL_GIB:-8}
FULL_PCT=${G07_FULL_PCT:-70}
FULL_RUNS=" ${G07_FULL_RUNS-5 10} "
OBJ=$((4 * 1024 * 1024))
mapfile -t OSDS < <(osd_ids)
COT=$CEPH_BUILD/bin/ceph-objectstore-tool
DELETED=$WORK/deleted.jsonl   # {"run", "pool", "pool_id", "holders", "client"} per deleted pool
: > "$DELETED"

osd_used() {
  ceph osd df -f json | python3 -c 'import json,sys
n=[x for x in json.load(sys.stdin)["nodes"] if x["id"]==int(sys.argv[1])][0]
print(n["kb_used"]*1024, n["kb"]*1024)' "$1"
}

fill_pool_for() {  # fill_pool_for X -> name of X's fill pool, created and upmapped on first use
  local x=$1 f fid s
  f=g07fill-$TS-osd$x
  if ! ceph osd pool ls | grep -qx "$f"; then
    ceph osd pool create "$f" 32 32 replicated --size 1 --yes-i-really-mean-it >/dev/null
    ceph osd pool set "$f" pg_autoscale_mode off >/dev/null
    ceph osd pool set "$f" min_size 1 >/dev/null
    ceph osd pool application enable "$f" rados >/dev/null
    fid=$(pool_id_of "$f")
    for s in $(seq 0 31); do ceph osd pg-upmap "$(printf '%d.%x' "$fid" "$s")" "$x" >/dev/null; done
    wait_clean 600 >/dev/null || die "fill pool $f not clean"
  fi
  echo "$f"
}

for run in $(seq 1 "$RUNS"); do
  X=${OSDS[$(( (run - 1) % ${#OSDS[@]} ))]}
  full=false; [[ $FULL_RUNS == *" $run "* ]] && full=true
  run_begin "$run" "{\"osd\": $X, \"objects\": $COUNT, \"full_fill\": $full, \"check\": \"$CHECK\"}"

  # 1. a pool, deleted
  P=g07-$TS-r$run
  g_create_pool "$P"
  PID=$(pool_id_of "$P")
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$COUNT" --seed "$((700 + run))" \
    --out "$WORK/client-$run.jsonl" || die "write failed"
  wait_clean 600 || die "not clean after write"
  g_snapshot_holders "$P" "$WORK/holders-$run.json"
  note delete "$(g_delete_pool "$P" "$WORK/holders-$run.json")"
  echo "{\"run\": $run, \"pool\": \"$P\", \"pool_id\": $PID, \"holders\": \"$WORK/holders-$run.json\", \"client\": \"$WORK/client-$run.jsonl\"}" >> "$DELETED"
  ceph osd set noout >/dev/null

  # 2. unclean shutdown of X; the onode-walk rebuild must run
  kill_off=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
  kill_osd "$X" KILL
  restart_osd "$X"
  for k in $(seq 1 30); do
    tail -c +"$((kill_off + 1))" "$CEPH_BUILD/out/osd.$X.log" | grep -q "Allocation Recovery was completed" && break
    sleep 1
  done
  rebuild=$(tail -c +"$((kill_off + 1))" "$CEPH_BUILD/out/osd.$X.log" | python3 -c '
import json, sys
t = sys.stdin.read()
done = [l for l in t.splitlines() if "Allocation Recovery was completed" in l]
print(json.dumps({"full_recovery_from_onodes": "Run Full Recovery from ONodes" in t,
                  "completed": done[-1].split("read_allocation_from_drive_on_startup")[-1].strip()[:200] if done else None}))')
  note rebuild "$rebuild"
  wait_clean 600 || true

  # 3. fill X
  F=$(fill_pool_for "$X")
  read -r used total < <(osd_used "$X")
  if $full; then want=$(( total * FULL_PCT / 100 - used )); else want=$(( FILL_GIB * 1024 * 1024 * 1024 )); fi
  (( want > 0 )) || want=$(( FILL_GIB * 1024 * 1024 * 1024 ))
  nfill=$(( (want + OBJ - 1) / OBJ ))
  t0=$SECONDS
  # rados bench names objects benchmark_data_<host>_<pid>_object<i>; a fixed --run-name
  # does not fix the pid part, so overwrite through put of fixed names instead
  head -c "$OBJ" /dev/urandom > "$WORK/fillobj"
  seq 0 $((nfill - 1)) | xargs -P 16 -I{} "$CEPH_BUILD/bin/rados" -c "$CEPH_CONF" -p "$F" put "fill-{}" "$WORK/fillobj" 2>/dev/null \
    || die "fill failed"
  sleep 5
  read -r used2 total < <(osd_used "$X")
  note fill "{\"pool\": \"$F\", \"objects\": $nfill, \"bytes\": $((nfill * OBJ)), \"seconds\": $((SECONDS - t0)), \"used_before\": $used, \"used_after\": $used2, \"pct_after\": $(( used2 * 100 / total ))}"

  # 4. offline checks on X
  kill_osd "$X" TERM
  dev=$CEPH_BUILD/dev/osd$X
  "$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$dev" --command free-dump > "$WORK/free-$run.txt" 2>"$WORK/free-$run.err" \
    || die "free-dump failed on osd.$X"
  t0=$SECONDS
  "$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$dev" --command fsck --deep 1 > "$WORK/fsck-$run.txt" 2>&1 || true
  fsck_s=$((SECONDS - t0))
  "$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$dev" --command qfsck > "$WORK/qfsck-$run.txt" 2>&1 || true
  # X's PGs of every pool deleted so far, and a holders file with X only
  python3 - "$DELETED" "$X" "$WORK/xholders-$run.json" "$WORK/xclient-$run.jsonl" > "$WORK/xpgs-$run.txt" <<'EOF'
import json, sys
deleted, x, hout, cout = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
hx, pgs = {}, []
with open(cout, "w") as co:
    for d in map(json.loads, open(deleted)):
        h = json.load(open(d["holders"]))
        mine = {pg for pg, a in h.items() if x in a}
        for pg in sorted(mine):
            hx[pg] = [x]; pgs.append(pg)
        for l in open(d["client"]):
            if json.loads(l)["pgid"] in mine:
                co.write(l)
json.dump(hx, open(hout, "w"))
print(",".join(pgs))
EOF
  xpgs=$(cat "$WORK/xpgs-$run.txt")
  ext='{"pass": null, "skipped": "vanilla"}'
  dig='{"pass": null, "skipped": "vanilla"}'
  if [[ $CHECK == retire ]]; then
    ext=$(python3 "$SCEN_DIR/g07check.py" --data-path "$dev" --cot "$COT" --free-dump "$WORK/free-$run.txt" --pgids "$xpgs") || true
    [[ -n $ext ]] || ext='{"pass": false, "error": "g07check produced no output"}'
    python3 "$SCEN_DIR/../vault-scan.py" "$COT" "$dev" "$X" "$WORK/mnt$X" --retired-only --pgids "$xpgs" > "$WORK/xscan-$run.jsonl" || true
    # pool id/name differ per deleted pool: check digests and presence only (markers were checked by g01)
    dig=$(python3 - "$GPOOL" "$WORK/xclient-$run.jsonl" "$WORK/xscan-$run.jsonl" "$WORK/xholders-$run.json" <<'EOF'
import json, subprocess, sys
gp, cl, sc, ho = sys.argv[1:5]
p = subprocess.run([sys.executable, gp, "check", "--client", cl, "--scan", sc, "--holders", ho,
                    "--pool-id", "-1", "--pool-name", "", "--mode", "retire"], capture_output=True, text=True)
r = json.loads(p.stdout)
r["pass"] = not (r["n_missing_collections"] or r["n_missing"] or r["n_mismatch"] or r["unreadable"])
r.pop("bad_markers", None)
print(json.dumps(r))
EOF
) || dig='{"pass": false, "error": "digest check failed"}'
  fi
  restart_osd "$X"
  ceph osd unset noout >/dev/null

  g07=$(python3 - "$WORK/fsck-$run.txt" "$WORK/qfsck-$run.txt" "$fsck_s" "$rebuild" "$ext" "$dig" <<'EOF'
import json, sys
fsck, qfsck, fsck_s, rebuild, ext, dig = sys.argv[1:7]
ft, qt = open(fsck).read(), open(qfsck).read()
rebuild, ext, dig = json.loads(rebuild), json.loads(ext), json.loads(dig)
r = {"fsck_deep": {"pass": "fsck success" in ft, "seconds": int(fsck_s), "tail": ft[-600:]},
     "qfsck": {"pass": "qfsck success" in qt, "tail": qt[-600:]},
     "rebuild": {"pass": bool(rebuild["full_recovery_from_onodes"] and rebuild["completed"]), **rebuild},
     "extents": ext, "digests": dig}
r["pass"] = all(v.get("pass") in (True, None) for v in r.values())
print(json.dumps(r))
EOF
)
  run_end "{\"g07\": $g07}"
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]; g = r["g07"]
r["pass"] = r["pass"] and g["pass"]
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
e, d = g["extents"], g["digests"]
print("g07 run %d osd.%s: %s  fsck=%s qfsck=%s rebuild=%s objects=%s free_overlap=%s digests=%s (checked %s) fill=%s%%" % (
  r["run"], r["params"]["osd"], "PASS" if r["pass"] else "FAIL", g["fsck_deep"]["pass"], g["qfsck"]["pass"],
  g["rebuild"]["pass"], e.get("objects"), len(e.get("free_overlap", [])) if "free_overlap" in e else "-",
  d.get("pass"), d.get("entries_checked"), r["notes"]["fill"]["pct_after"]), file=sys.stderr)
EOF
  [[ $(tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["g07"]["pass"])') == True ]] \
    || { log "g07: STOP condition in run $run"; break; }
done
if [[ $CHECK == remove ]]; then
  for f in $(ceph osd pool ls | grep "^g07fill-$TS-"); do ceph osd pool rm "$f" "$f" --yes-i-really-really-mean-it >/dev/null; done
else
  log "fill pools left: $(ceph osd pool ls | grep "^g07fill-$TS-" | paste -sd' '); delete them under the vanilla build"
fi
scenario_finish
