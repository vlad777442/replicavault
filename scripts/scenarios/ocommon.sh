#!/usr/bin/env bash
# Overwrite-retention scenario helpers (o01-o07). Source from a scenario script:
#
#   source "$(dirname "$0")/ocommon.sh"
#   ow_init <name> "$@"                    # scenario_init, results in results/ow
#   ow_run_begin RUN PARAMS
#   ...prepare...; ow_manifest POOL $RUN_DIR/m0.jsonl; E=$(ow_wait_boundary)
#   ...workload, with an op log...; ow_check_epoch E
#   ow_evaluate POOL E m0.jsonl ops.jsonl  # touched set, expect files, offline scan
#                                          # of every OSD (restore + fsck), Q2/Q3
#   ow_run_end '{extra json}'
#   ow_finish                              # batch deep fsck, results/ow/<name>-<ts>.json
#
# One epoch per workload (OW_CRITERIA.md). The epoch is the OSDs' placeholder clock,
# floor(now / rv_epoch_seconds) (BlueStore::_rv_record); every OSD runs on this host's
# clock, so the client computes the same value. The epoch-start manifest is taken
# before the boundary with no I/O running, and the workload starts after it.
#
# On the pgd build there are no records: the same checks run, and the restore
# failures they show are the baseline losses (CLAUDE.md rule 8).
#
# On the rc build (the rc regression) record epochs run on each OSD's own vault clock
# (`rv clock dump`), so their phases differ: ow_wait_boundary waits until every OSD is in
# a new epoch with OW_EPOCH_ROOM s (60) left in each (as rcommon's rc_wait_new_epoch),
# records the per-OSD epochs in $RUN_DIR/epochs-E.json, and returns osd.0's epoch as the
# label E that the op log and the checks use. Expect lines then carry each holder's own
# epoch start ("start", vault seconds), and Q2 counts each OSD's records of its own
# epoch. Results go to RV_RESULTS_SUBDIR if set (results/ow is frozen).
export RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-ow}
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

OWS=$SCEN_DIR/..
OWSPARSE=${OWSPARSE:-$CEPH_BUILD/owtools/owsparse}
COT=$CEPH_BUILD/bin/ceph-objectstore-tool
RV_SCRUB=${RV_SCRUB:-run}

ow_init() {
  scenario_init "$@"
  case $MODE in
    pgd|ow|rc) ;;
    *) die "overwrite scenarios need the pgd, ow or rc build (installed: $MODE)" ;;
  esac
  [[ -x $OWSPARSE ]] || die "owsparse not built (scripts/owsparse.cc)"
  local n v e
  EPOCH_S=${OW_EPOCH_S:-300}
  OW_RETAIN=false
  if [[ $MODE == ow || $MODE == rc ]]; then
    for n in $(osd_ids); do
      v=$(ceph tell "osd.$n" config get rv_overwrite_retention -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["rv_overwrite_retention"])')
      e=$(ceph tell "osd.$n" config get rv_epoch_seconds -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["rv_epoch_seconds"])')
      [[ $v == true ]] || die "osd.$n: rv_overwrite_retention=$v (set it in $CEPH_CONF [osd] before the switch)"
      [[ $e == "$EPOCH_S" ]] || die "osd.$n: rv_epoch_seconds=$e, expected $EPOCH_S"
    done
    OW_RETAIN=true
  fi
  log "epoch length $EPOCH_S s, retention $OW_RETAIN"
}

ow_epoch_now() { echo $(( $(date +%s) / EPOCH_S )); }

# ow_clocks OUT: every OSD's `rv clock dump` (rc)
ow_clocks() {
  local n res="{"
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" rv clock dump -f json 2>/dev/null || echo '{}'),"
  done
  echo "${res%,}}" > "$1"
  # rv_epoch_clock=wall: an epoch starts on the wall clock, records and vault entries carry
  # vault time; so add the wall time of the dump and each epoch's start in vault seconds
  # (1 s early: records of the epoch carry its exact start, rv.ow.start_vt)
  python3 - "$1" <<'PYEOF'
import json, sys, time
p = sys.argv[1]; c = json.load(open(p)); w = time.time_ns()
for v in c.values():
    if v and "epoch" in v:
        v["wall_ns"] = w
        es = v["epoch_seconds"]
        v["start_vs"] = (v["vt_ns"] - w) / 1e9 + v["epoch"] * es - 1 if v.get("epoch_wall") else v["epoch"] * es
json.dump(c, open(p, "w"))
PYEOF
}

# ow_wait_boundary -> the new epoch, 2 s after its start (rc: see the header)
ow_wait_boundary() {
  local now next c w e
  if [[ $MODE != rc ]]; then
    now=$(date +%s)
    next=$(( (now / EPOCH_S + 1) * EPOCH_S ))
    sleep $(( next - now + 2 ))
    echo $(( next / EPOCH_S ))
    return
  fi
  c=$RUN_DIR/clock-wait.json
  ow_clocks "$c"
  w=$(python3 -c 'import json,sys,math
c = json.load(open(sys.argv[1])); room = int(sys.argv[2])
left = [((v["epoch"] + 1) * v["epoch_seconds"] - (v["wall_ns"] if v.get("epoch_wall") else v["vt_ns"]) / 1e9) for v in c.values()]
es = list(c.values())[0]["epoch_seconds"]
t0 = max(math.ceil(l / 0.999) for l in left) + 2
for t in range(t0, t0 + 2 * es):
    if all(es - ((es - l) + 0.999 * t) % es >= room for l in left):
        print(t); break
else:
    print(-1)' "$c" "${OW_EPOCH_ROOM:-60}")
  [[ $w -ge 0 ]] || die "no moment with ${OW_EPOCH_ROOM:-60} s left in every OSD's epoch"
  # epoch numbers that do not follow the wall clock (rv_epoch_seconds was shorter before on
  # this cluster) give an absurd wait: 513 years on 2026-12-25
  (( w <= 4 * EPOCH_S )) || die "epoch numbers do not follow the wall clock (wait $w s): needs a cluster that never had shorter epochs"
  sleep "$w"
  ow_clocks "$c"
  e=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["0"]["epoch"])' "$c")
  python3 -c 'import json,sys
c = json.load(open(sys.argv[1]))
print(json.dumps({**{n: v["epoch"] for n, v in c.items()}, "_es": list(c.values())[0]["epoch_seconds"], "_start": {n: v["start_vs"] for n, v in c.items()}}))' "$c" \
    > "$RUN_DIR/epochs-$e.json"
  echo "$e"
}

# ow_seconds_left E -> seconds until epoch E ends (rc: on the first OSD to leave it)
ow_seconds_left() {
  if [[ $MODE != rc ]]; then echo $(( ($1 + 1) * EPOCH_S - $(date +%s) )); return; fi
  ow_clocks "$RUN_DIR/clock-left.json"
  python3 -c 'import json,sys
c = json.load(open(sys.argv[1])); e = json.load(open(sys.argv[2]))
print(int(min(((e[n] + 1) * v["epoch_seconds"] - (v["wall_ns"] if v.get("epoch_wall") else v["vt_ns"]) / 1e9) for n, v in c.items() if "epoch" in v)))' \
    "$RUN_DIR/clock-left.json" "$RUN_DIR/epochs-$1.json"
}

# ow_check_epoch E: true iff the clock is still in epoch E (the workload fitted; rc:
# every OSD still in its own epoch of E)
ow_check_epoch() {
  if [[ $MODE != rc ]]; then [[ $(ow_epoch_now) == "$1" ]]; return; fi
  ow_clocks "$RUN_DIR/clock-check.json"
  python3 -c 'import json,sys
c = json.load(open(sys.argv[1])); e = json.load(open(sys.argv[2]))
sys.exit(0 if all(c.get(n, {}).get("epoch") == v for n, v in e.items() if not n.startswith("_")) else 1)' \
    "$RUN_DIR/clock-check.json" "$RUN_DIR/epochs-$1.json"
}

ow_run_begin() {
  run_begin "$@"
  RUN_DIR=$WORK/run-$RUN
  mkdir -p "$RUN_DIR"
  OW_EVALS=()
}

pool_id_of() {
  ceph osd pool ls detail -f json | python3 -c 'import json,sys
print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$1"
}

pg_num_of() {
  ceph osd pool get "$1" pg_num -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["pg_num"])'
}

# ow_pool NAME PGS [APP]: replicated, size 3, min_size 2, autoscale off
ow_pool() {
  local name=$1 pgs=${2:-32} app=${3:-rados}
  ceph osd pool create "$name" "$pgs" "$pgs" replicated >/dev/null || die "create $name"
  ceph osd pool set "$name" pg_autoscale_mode off >/dev/null
  ceph osd pool application enable "$name" "$app" >/dev/null
  wait_clean 600 || die "$name not clean after create"
}

ow_holders() { ceph pg ls-by-pool "$1" -f json | python3 "$OWS/owrun.py" holders > "$2"; }

# ow_manifest POOL OUT [--snap ID] [--names FILE]
ow_manifest() {
  local pool=$1 out=$2; shift 2
  python3 "$OWS/owmanifest.py" take "$OWSPARSE" "$CEPH_CONF" "$pool" "$out" "$@" >/dev/null \
    || die "manifest of $pool failed"
}

# ow_counters OUT: the rv_* perf counters of every OSD (since its last start), and
# bluestore's deferred-write counters; {} per OSD on the pgd build
ow_counters() {
  local n res="{"
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" perf dump bluestore -f json | python3 -c '
import json,sys
b = json.load(sys.stdin).get("bluestore", {})
print(json.dumps({k: b[k] for k in b if k.startswith("rv_") or k in (
    "write_big_deferred", "write_small_deferred", "write_small_new", "write_big",
    "write_small", "write_penalty_read_ops", "gc_merged")}))'),"
  done
  echo "${res%,}}" > "$1"
}

# ow_offline POOL_ID EXPDIR OUTDIR: stop each OSD in turn (noout), scan and restore
# from its store (owrestore.py), regular fsck (RV_FSCK=off skips it), restart; records
# the restart time (report only: "OSD startup time")
ow_offline() {
  local pid=$1 expdir=$2 outdir=$3 n t0 exp out
  mkdir -p "$outdir"
  ceph osd set noout >/dev/null
  echo -n "{" > "$outdir/startup.json"
  for n in $(osd_ids); do
    kill_osd "$n" TERM >/dev/null 2>&1
    exp=()
    [[ -s $expdir/expect-$n.jsonl ]] && exp=(--expect "$expdir/expect-$n.jsonl")
    python3 "$OWS/owrestore.py" "$COT" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
      --pool "$pid" --epoch-seconds "$EPOCH_S" "${exp[@]}" > "$outdir/scan-$n.jsonl" \
      2> "$outdir/scan-$n.err" || log "owrestore on osd.$n failed (see scan-$n.err)"
    if [[ ${RV_FSCK:-regular} != off ]]; then
      out=$("$CEPH_BUILD/bin/ceph-bluestore-tool" --path "$CEPH_BUILD/dev/osd$n" --command fsck 2>&1 \
            | grep -E 'fsck (success|status)|error|ERROR' | tail -3)
      printf '%s\n' "$out" > "$outdir/fsck-$n.txt"
    fi
    t0=$(date +%s.%N)
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart after the scan"
    echo -n "\"$n\": $(python3 -c 'import sys,time; print(round(time.time()-float(sys.argv[1]),2))' "$t0")," >> "$outdir/startup.json"
  done
  sed -i 's/,$/}/' "$outdir/startup.json"
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || log "not clean after the offline scan"
}

# ow_evaluate POOL E M0 OPS [TAG]: everything after one epoch's workload
#   - M1 (manifest now), the touched set = M0/M1 diff + names in the op log
#   - expect files for each touched object's primary and retainer (holders at E start:
#     $RUN_DIR/holders.json, taken by the scenario before the workload)
#   - the offline scan of every OSD, then owrun.py evaluate -> $RUN_DIR/eval-TAG.json
# With several epochs in a run, call it once per epoch with OW_SCAN_LATER=1 for all
# but the last: the scan then covers every epoch's expect lines at once.
ow_evaluate() {
  local pool=$1 E=$2 m0=$3 ops=$4 tag=${5:-$2} pid pgn d
  d=$RUN_DIR/ev-$tag
  mkdir -p "$d"
  pid=$(pool_id_of "$pool"); pgn=$(pg_num_of "$pool")
  ow_manifest "$pool" "$d/m1.jsonl"
  python3 "$OWS/owmanifest.py" diff "$m0" "$d/m1.jsonl" > "$d/diff.json"
  python3 - "$d/diff.json" "$ops" > "$d/names.txt" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
names = set(d["changed"]) | set(d["created"]) | set(d["removed"])
for l in open(sys.argv[2]):
    names.add(json.loads(l)["name"])
print("\n".join(sorted(names)))
EOF
  python3 "$OWS/owrun.py" unique "$ops" "$E" "$m0" > "$d/unique.json"
  local ep=()
  [[ $MODE == rc ]] && ep=(--epochs "$RUN_DIR/epochs-$E.json")
  python3 "$OWS/owrun.py" expect "$pid" "$pgn" "$RUN_DIR/holders.json" "$E" "$m0" "$d/names.txt" "$d/exp" \
    "${ep[@]}" >/dev/null
  OW_EVALS+=("$tag:$E")
  [[ -n ${OW_SCAN_LATER:-} ]] && return 0
  ow_counters "$RUN_DIR/counters.json"
  # one expect file per OSD across every epoch evaluated in this run
  mkdir -p "$RUN_DIR/exp-all"
  local t n
  for n in $(osd_ids); do
    : > "$RUN_DIR/exp-all/expect-$n.jsonl"
    for t in "${OW_EVALS[@]}"; do
      [[ -s $RUN_DIR/ev-${t%%:*}/exp/expect-$n.jsonl ]] && cat "$RUN_DIR/ev-${t%%:*}/exp/expect-$n.jsonl" >> "$RUN_DIR/exp-all/expect-$n.jsonl"
    done
  done
  ow_offline "$pid" "$RUN_DIR/exp-all" "$RUN_DIR/scan"
  for t in "${OW_EVALS[@]}"; do
    ep=()
    [[ $MODE == rc ]] && ep=(--epochs "$RUN_DIR/epochs-${t##*:}.json")
    python3 "$OWS/owrun.py" evaluate "$RUN_DIR/holders.json" "$RUN_DIR/ev-${t%%:*}/exp" "$RUN_DIR/scan" \
      "$RUN_DIR/ev-${t%%:*}/unique.json" "${t##*:}" "${ep[@]}" > "$RUN_DIR/eval-${t%%:*}.json" \
      || die "evaluate ${t%%:*} failed"
  done
}

# ow_run_end [EXTRA_JSON] [Q3_RULE]: scrub, then one run record in $RUNS_FILE.
# Q3_RULE: both (default; runs without recovery) or one (o06).
ow_run_end() {
  local extra=${1:-} rule=${2:-both} scrub_ok=null inc_ok=null pool
  [[ -n $extra ]] || extra='{}'
  if [[ $RV_SCRUB == run ]]; then
    scrub_ok=true; inc_ok=true
    for pool in "$POOL" "${EXTRA_POOLS[@]:-}"; do
      [[ -z $pool ]] && continue
      deep_scrub_all "$pool" 1800 || scrub_ok=false
      check_inconsistent "$pool" 2>>"$WORK/inc-$RUN.txt" || inc_ok=false
    done
  fi
  printf '%s' "$extra" > "$RUN_DIR/extra.json"
  python3 - "$RUNS_FILE" "$RUN" "$RUN_PARAMS" "$RUN_DIR" "$RUN_NOTES" "$scrub_ok" "$inc_ok" \
           "$((SECONDS - RUN_START))" "$rule" "$MODE" "${OW_EVALS[@]}" <<'EOF'
import json, os, sys
(runs_file, run, params, rd, notes_file, scrub_ok, inc_ok, dur, rule, mode) = sys.argv[1:11]
evals = sys.argv[11:]
notes = {}
for l in open(notes_file):
    notes.update(json.loads(l))
ev = {}
for t in evals:
    tag = t.split(":")[0]
    ev[tag] = json.load(open(os.path.join(rd, "eval-%s.json" % tag)))
fsck = {}
sd = os.path.join(rd, "scan")
for f in sorted(os.listdir(sd)) if os.path.isdir(sd) else []:
    if f.startswith("fsck-"):
        t = open(os.path.join(sd, f)).read()
        fsck[f[5:-4]] = {"pass": "fsck success" in t, "output": t[-300:]}
    if f.startswith("scan-") and f.endswith(".err"):
        t = open(os.path.join(sd, f)).read().strip()
        if t:
            notes.setdefault("scan_stderr", {})[f[5:-4]] = t[-500:]
startup = json.load(open(os.path.join(sd, "startup.json"))) if os.path.exists(os.path.join(sd, "startup.json")) else {}
counters = json.load(open(os.path.join(rd, "counters.json"))) if os.path.exists(os.path.join(rd, "counters.json")) else {}
planerr = sum(c.get("rv_planerr", 0) for c in counters.values()) if mode in ("ow", "rc") else None
q3k = "pass_both" if rule == "both" else "pass_one"
rec = {"run": int(run), "params": json.loads(params), "notes": notes,
       "epochs": {t: {"epoch": e["epoch"], "q2": e["q2"], "q3": e["q3"], "meta": e["meta"]} for t, e in ev.items()},
       "q3_rule": rule, "fsck": fsck, "startup_s": startup, "counters": counters,
       "planerr": planerr, "deep_scrub_ok": json.loads(scrub_ok), "inconsistent_ok": json.loads(inc_ok),
       "duration_s": int(dur), **json.load(open(os.path.join(rd, "extra.json")))}
rec["q2_pass"] = all(e["q2"]["pass"] for e in ev.values())
rec["q3_pass"] = all(e["q3"][q3k] for e in ev.values())
rec["fsck_pass"] = all(v["pass"] for v in fsck.values()) if fsck else None
rec["pass"] = (rec["q2_pass"] and rec["q3_pass"] and rec["fsck_pass"] in (True, None)
               and planerr in (0, None) and scrub_ok != "false" and inc_ok != "false"
               and rec.get("epoch_fit", True))
open(runs_file, "a").write(json.dumps(rec) + "\n")
q3s = " ".join("%s:%d/%d both, %d one-only, %d neither" % (
    t, e["q3"]["both"], e["q3"]["objects"], e["q3"]["primary_only"] + e["q3"]["retainer_only"],
    e["q3"]["neither"]) for t, e in ev.items())
print("run %s [%s]: %s  q2=%s q3=%s fsck=%s planerr=%s  (%s)" % (
    run, mode, "PASS" if rec["pass"] else "FAIL", rec["q2_pass"], rec["q3_pass"], rec["fsck_pass"],
    planerr, q3s), file=sys.stderr)
EOF
}

ow_finish() {
  SCEN_FINISHED=1
  local deep='{"pass": null, "skipped": "RV_DEEP_FSCK_BATCH=0"}'
  if [[ ${RV_DEEP_FSCK_BATCH:-1} == 1 ]]; then
    log "batch deep fsck on every OSD"
    deep=$(fsck_all_osds deep)
  fi
  python3 - "$RUNS_FILE" "$OUT" "$SCENARIO" "$TS" "$MODE" "$CEPH_GIT" "$SCEN_CMD" "$POOL" \
           "$((SECONDS - SCEN_START))" "$(cat "$CEPH_BUILD/bin/ceph-osd.build" 2>/dev/null)" "$deep" "$EPOCH_S" <<'EOF'
import json, sys
runs_file, out, scen, ts, mode, git, cmd, pool, dur, marker, deep, es = sys.argv[1:13]
deep = json.loads(deep)
runs = [json.loads(l) for l in open(runs_file)]
summary = {"runs": len(runs), "runs_passed": sum(r["pass"] for r in runs),
           "q2_pass": sum(r["q2_pass"] for r in runs), "q3_pass": sum(r["q3_pass"] for r in runs)}
res = {"scenario": scen, "timestamp": ts, "mode": mode, "ceph_git": git,
       "osd_build_marker": marker, "command": cmd, "pool": pool, "epoch_seconds": int(es),
       "duration_s": int(dur), "summary": summary, "batch_deep_fsck": deep,
       "result": "pass" if runs and summary["runs_passed"] == len(runs) and deep.get("pass") in (True, None) else "fail",
       "runs": runs}
json.dump(res, open(out, "w"), indent=1)
print(f"{scen} [{mode}]: {summary['runs_passed']}/{len(runs)} runs passed "
      f"(q2 {summary['q2_pass']}, q3 {summary['q3_pass']}), batch deep fsck {deep.get('pass')} -> {out}", file=sys.stderr)
# the pgd baseline is expected to fail Q3: exit 0 there, the result file says it
sys.exit(0 if res["result"] == "pass" or mode == "pgd" else 1)
EOF
}

# --- RBD and fio (o01-o03, o05, o07) ---------------------------------------------
# fio links the distro librbd (notes/environment.md); CEPH_CONF (lib.sh) points it at
# the vstart cluster, and the pool and image names exist only there.
FIO=${FIO:-fio}
ow_fio() { env -u LD_LIBRARY_PATH CEPH_CONF="$CEPH_CONF" "$FIO" "$@"; }

# ow_rbd_image POOL IMG SIZE -> prints the image's data object prefix (rbd_data.<id>)
ow_rbd_image() {
  local pool=$1 img=$2 size=$3
  "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" create --size "$size" --image-feature layering "$pool/$img" 2>/dev/null \
    || die "rbd create $pool/$img"
  "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" info "$pool/$img" --format json 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["block_name_prefix"])'
}
rbd() { "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" "$@" 2>/dev/null; }

# ow_fio_job NAME POOL IMG OUTJSON fio-args...: one fio job on the rbd engine
ow_fio_job() {
  local name=$1 pool=$2 img=$3 out=$4; shift 4
  ow_fio --name="$name" --ioengine=rbd --clientname=admin --pool="$pool" --rbdname="$img" \
    --direct=1 --output-format=json --output="$out" "$@" >/dev/null 2>"$out.err" \
    || die "fio $name failed: $(tail -3 "$out.err")"
}

# ow_fio_summary JSON -> {"write"|"read": {iops, bw_MiBps, clat p50/p99 ms, ios}}
ow_fio_summary() {
  python3 - "$1" <<'PY'
import json, sys
j = json.load(open(sys.argv[1]))["jobs"][0]
out = {}
for k in ("read", "write"):
    s = j[k]
    if s["total_ios"] == 0:
        continue
    p = s["clat_ns"].get("percentile", {})
    out[k] = {"ios": s["total_ios"], "iops": round(s["iops"], 1), "bw_MiBps": round(s["bw_bytes"] / 2**20, 2),
              "clat_p50_ms": round(p.get("50.000000", 0) / 1e6, 3), "clat_p99_ms": round(p.get("99.000000", 0) / 1e6, 3),
              "runtime_s": round(j["job_runtime"] / 1000, 1)}
print(json.dumps(out))
PY
}

# --- attacker settings (o05; OW_CRITERIA.md Q4) -------------------------------------
# deferred1m: bluestore_prefer_deferred_size_hdd and _ssd = 1 MiB; blob4m:
# bluestore_max_blob_size = 4 MiB; compress: bluestore_compression_mode=force;
# ssdclass: bluestore_prefer_deferred_size_hdd=0 (not an attacker setting: Q4's
# SSD-class path share).
# All are runtime options of the OSDs; `ceph config set` is what the attacker can do.
ow_setting_opts() {
  case $1 in
    default) ;;
    deferred1m) echo "bluestore_prefer_deferred_size_hdd=1048576 bluestore_prefer_deferred_size_ssd=1048576" ;;
    blob4m) echo "bluestore_max_blob_size=4194304" ;;
    compress) echo "bluestore_compression_mode=force" ;;
    # the SSD-class path on these HDD OSDs (Phase 0 option (b), OW_CRITERIA.md):
    # no deferred big writes; path shares only, not latency
    ssdclass) echo "bluestore_prefer_deferred_size_hdd=0" ;;
    *) die "unknown setting $1" ;;
  esac
}
ow_setting_apply() {
  local kv n k v got
  for kv in $(ow_setting_opts "$1"); do
    k=${kv%%=*}; v=${kv#*=}
    ceph config set osd "$k" "$v" || die "config set $k"
  done
  sleep 3
  for kv in $(ow_setting_opts "$1"); do
    k=${kv%%=*}; v=${kv#*=}
    for n in $(osd_ids); do
      got=$(ceph tell "osd.$n" config get "$k" -f json | python3 -c 'import json,sys; print(list(json.load(sys.stdin).values())[0])')
      [[ $got == "$v" ]] || die "osd.$n: $k=$got after config set, expected $v"
    done
  done
  log "setting $1 applied: $(ow_setting_opts "$1")"
}
ow_setting_clear() {
  local kv
  for kv in $(ow_setting_opts "$1"); do ceph config rm osd "${kv%%=*}" || true; done
  sleep 3
}
