#!/usr/bin/env bash
# Reclaimer scenario helpers (r01-r11, RC_CRITERIA.md). Source from a scenario script:
#
#   source "$(dirname "$0")/rcommon.sh"
#   rc_init <name> "$@"                 # scenario_init; results in results/rc
#   rc_policy_set FILE                  # install as the OSDs' policy file (root, 0644)
#   E=$(rc_wait_new_epoch)              # every OSD in a new record epoch -> {"osd": epoch}
#   rc_scan TAG POOL_IDS                # stop each OSD, scan its vault and retired
#                                       # collections of those pools, restart
#   rc_check TAG0 TAG1                  # rcexpiry.py per OSD: early, late, rerecord
#
# The same script runs on the ow build first (CLAUDE.md rule 9). There nothing is
# released, the OSDs have no vault clock, and rc_check runs rcexpiry.py --baseline:
# the check is that nothing was released.
#
# Scans use the ow build's ceph-objectstore-tool (RC_COT). The rc tool would start the
# store's vault clock at mount and renew the persisted high-water mark H, which is the
# value the checks compare against.
export RV_RESULTS_SUBDIR=rc
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

RCS=$SCEN_DIR/..
RC_POLICY=${RC_POLICY:-/etc/replicavault/policy.conf}   # the node5 build's RV_POLICY_PATH
RC_COT=${RC_COT:-$CEPH_BUILD/bin/ceph-objectstore-tool.ow}
COT=$CEPH_BUILD/bin/ceph-objectstore-tool.ow
OWSPARSE=${OWSPARSE:-$CEPH_BUILD/owtools/owsparse}
RC_BOUND=${RC_BOUND:-600}

pool_id_of() {
  ceph osd pool ls detail -f json | python3 -c 'import json,sys
print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$1"
}

rc_init() {
  scenario_init "$@"
  case $MODE in
    ow) RC=false ;;
    rc) RC=true ;;
    *) die "reclaimer scenarios need the ow (baseline) or rc build (installed: $MODE)" ;;
  esac
  [[ -x $RC_COT ]] || die "$RC_COT missing"
  local n v
  EPOCH_S=$(ceph tell osd.0 config get rv_epoch_seconds -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["rv_epoch_seconds"])')
  for n in $(osd_ids); do
    v=$(ceph tell "osd.$n" config get rv_overwrite_retention -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["rv_overwrite_retention"])')
    [[ $v == true ]] || die "osd.$n: rv_overwrite_retention=$v"
  done
  sudo -n true 2>/dev/null || die "the policy file needs root: sudo -n must work"
  log "rc=$RC epoch $EPOCH_S s, policy $RC_POLICY, scan tool $RC_COT"
}

# rc_policy_set FILE: root:root 0644 at $RC_POLICY (parent root-owned, 0755); a copy
# goes to $WORK for the checks. The OSDs re-read it within rv_policy_check_interval.
RC_POLICY_N=0
rc_policy_set() {
  local f=$1
  sudo -n install -d -o root -g root -m 0755 "$(dirname "$RC_POLICY")"
  sudo -n install -o root -g root -m 0644 "$f" "$RC_POLICY.new"
  sudo -n mv -f "$RC_POLICY.new" "$RC_POLICY"
  RC_POLICY_N=$((RC_POLICY_N + 1))
  cp "$f" "$WORK/policy-$RC_POLICY_N.conf"
  RC_POLICY_CUR=$WORK/policy-$RC_POLICY_N.conf
  log "policy $RC_POLICY_N installed: $(grep -v '^#' "$f" | tr '\n' ' ')"
}

# rc_clocks OUT: every OSD's `rv clock dump` ({} on ow, which has no vault clock)
rc_clocks() {
  local n res="{"
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" rv clock dump -f json 2>/dev/null || echo '{}'),"
  done
  echo "${res%,}}" > "$1"
}

# rc_wait_new_epoch -> JSON {"osd": epoch, ..., "_es": epoch_seconds}, 2 s after every
# OSD entered a new record epoch. On ow: the wall-clock epoch, the same for all.
rc_wait_new_epoch() {
  local c=$WORK/clock-wait.json w
  if ! $RC; then
    local now next
    now=$(date +%s); next=$(( (now / EPOCH_S + 1) * EPOCH_S ))
    sleep $(( next - now + 2 ))
    python3 -c 'import json,sys; e=int(sys.argv[1]); print(json.dumps({**{n: e for n in sys.argv[3:]}, "_es": int(sys.argv[2])}))' \
      $(( next / EPOCH_S )) "$EPOCH_S" $(osd_ids)
    return
  fi
  rc_clocks "$c"
  # the longest wait over the OSDs, each by its own vault clock (0.999 x real time)
  w=$(python3 -c 'import json,sys,math
c = json.load(open(sys.argv[1]))
print(max(math.ceil(((v["epoch"] + 1) * v["epoch_seconds"] - v["vt_ns"] / 1e9) / 0.999) for v in c.values()))' "$c")
  sleep $(( w + 2 ))
  rc_clocks "$c"
  python3 -c 'import json,sys
c = json.load(open(sys.argv[1]))
print(json.dumps({**{n: v["epoch"] for n, v in c.items()}, "_es": list(c.values())[0]["epoch_seconds"]}))' "$c"
}

# rc_epoch_seconds_left EPOCHS_JSON -> seconds until the first OSD leaves its epoch
rc_epoch_seconds_left() {
  if ! $RC; then
    python3 -c 'import json,sys,time; e=json.loads(sys.argv[1]); es=e["_es"]; print(int((e["0"] + 1) * es - time.time()))' "$1"
    return
  fi
  rc_clocks "$WORK/clock-left.json"
  python3 -c 'import json,sys
c = json.load(open(sys.argv[1])); e = json.loads(sys.argv[2])
print(int(min(((e[n] + 1) * v["epoch_seconds"] - v["vt_ns"] / 1e9) for n, v in c.items())))' "$WORK/clock-left.json" "$1"
}

# rc_scan TAG POOL_IDS(csv) [--data]: stop each OSD (noout), scan its vault entries and
# records of those pools, its retired collections of those pools and its persisted clock
# into $WORK/scan-TAG-N.jsonl, restart. Without --data the scan only lists (no data
# reads); with it, each entry and retired object also gets its data sha256.
# RC_FSCK=quick also runs a quick fsck per OSD ($WORK/fsck-TAG-N.txt). RC_EXPDIR (with
# RC_RESTORE_POOL, a pool ID) also restores the expect-N.jsonl lines there from each
# OSD alone ($WORK/restore-TAG-N.jsonl).
rc_scan() {
  local tag=$1 pools=$2 data=${3:-} n lo=(--list-only) out
  [[ $data == --data ]] && lo=()
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    kill_osd "$n" TERM >/dev/null 2>&1
    python3 "$RCS/vault-scan.py" "$RC_COT" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
      --retired --rv-clock --pools "$pools" "${lo[@]}" > "$WORK/scan-$tag-$n.jsonl" \
      2> "$WORK/scan-$tag-$n.err" || log "scan of osd.$n failed (scan-$tag-$n.err)"
    if [[ -n ${RC_EXPDIR:-} && -s $RC_EXPDIR/expect-$n.jsonl ]]; then
      # restore from this OSD alone (owrestore.py); expect lines carry "start" on rc
      python3 "$RCS/owrestore.py" "$RC_COT" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
        --pool "$RC_RESTORE_POOL" --epoch-seconds "$EPOCH_S" --expect "$RC_EXPDIR/expect-$n.jsonl" \
        > "$WORK/restore-$tag-$n.jsonl" 2> "$WORK/restore-$tag-$n.err" \
        || log "owrestore on osd.$n failed (restore-$tag-$n.err)"
    fi
    if [[ ${RC_FSCK:-} == quick ]]; then
      out=$("$CEPH_BUILD/bin/ceph-bluestore-tool.ow" --path "$CEPH_BUILD/dev/osd$n" --command fsck 2>&1 \
            | grep -E 'fsck (success|status)|error|ERROR' | tail -3)
      printf '%s\n' "$out" > "$WORK/fsck-$tag-$n.txt"
    fi
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart after the scan"
  done
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || log "not clean after the scan"
}

# rc_check TAG0 TAG1 [POLICY]: rcexpiry.py per OSD -> $WORK/check-TAG1-N.json; prints
# {"pass", "per_osd": {...}} (summary fields only)
rc_check() {
  local t0=$1 t1=$2 pol=${3:-$RC_POLICY_CUR} n base=()
  $RC || base=(--baseline)
  for n in $(osd_ids); do
    python3 "$RCS/rcexpiry.py" --policy "$pol" --before "$WORK/scan-$t0-$n.jsonl" \
      --after "$WORK/scan-$t1-$n.jsonl" --bound "$RC_BOUND" "${base[@]}" \
      > "$WORK/check-$t1-$n.json" || true
  done
  python3 - "$WORK" "$t1" $(osd_ids) <<'EOF'
import json, sys
work, tag, osds = sys.argv[1], sys.argv[2], sys.argv[3:]
per, ok = {}, True
for n in osds:
    try:
        c = json.load(open("%s/check-%s-%s.json" % (work, tag, n)))
    except (OSError, ValueError) as e:
        c = {"pass": False, "error": str(e)}
    ok = ok and c.get("pass", False)
    per[n] = {k: c.get(k) for k in ("pass", "error", "h", "items_before", "items_after",
                                    "released", "released_bytes", "early_count", "late_count",
                                    "due_present", "never", "rerecord", "early", "late",
                                    "late_strict", "present_by_kind_role")}
print(json.dumps({"pass": ok, "per_osd": per}))
EOF
}

# rc_statfs OUT: BlueStore statfs per OSD (`perf dump bluestore`: allocated and
# stored) plus `ceph df` pool figures, for "space returns"
rc_statfs() {
  local n res="{\"osd\": {"
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" perf dump bluestore -f json | python3 -c '
import json,sys; b = json.load(sys.stdin)["bluestore"]
print(json.dumps({k: b.get(k) for k in ("allocated", "stored")}))'),"
  done
  res="${res%,}}, \"df\": $(ceph df -f json)}"
  echo "$res" > "$1"
}

# rc_counters OUT: every OSD's `rv counters dump` (per-pool totals) and the
# replicavault perf counters ({} on ow)
rc_counters() {
  local n res="{"
  for n in $(osd_ids); do
    res+="\"$n\": {\"dump\": $(ceph tell "osd.$n" rv counters dump -f json 2>/dev/null || echo '{}'),"
    res+=" \"perf\": $(ceph tell "osd.$n" perf dump replicavault -f json 2>/dev/null || echo '{}')},"
  done
  echo "${res%,}}" > "$1"
}

# rc_run_end JSON: one run record (must carry "pass") into $RUNS_FILE
rc_run_end() {
  python3 - "$1" "$RUN" "$((SECONDS - RUN_START))" "$RUN_NOTES" >> "$RUNS_FILE" <<'PY'
import json, sys
r = json.loads(sys.argv[1])
notes = {}
for l in open(sys.argv[4]):
    notes.update(json.loads(l))
print(json.dumps({"run": int(sys.argv[2]), "duration_s": int(sys.argv[3]), **r, "notes": notes}))
PY
  log "run $RUN: pass=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["pass"])' "$1")"
}

# rc_finish: batch deep fsck (RV_DEEP_FSCK_BATCH=0 skips it, and the result says so),
# then results/rc/<name>-<ts>.json
rc_finish() {
  SCEN_FINISHED=1
  local deep='{"pass": null, "skipped": "RV_DEEP_FSCK_BATCH=0"}'
  if [[ ${RV_DEEP_FSCK_BATCH:-1} == 1 ]]; then
    log "batch deep fsck on every OSD"
    deep=$(fsck_all_osds deep)
  fi
  python3 - "$RUNS_FILE" "$OUT" "$SCENARIO" "$TS" "$MODE" "$CEPH_GIT" "$SCEN_CMD" \
           "$((SECONDS - SCEN_START))" "$(cat "$CEPH_BUILD/bin/ceph-osd.build" 2>/dev/null)" "$deep" <<'PY'
import json, sys
runs_file, out, scen, ts, mode, git, cmd, dur, marker, deep = sys.argv[1:11]
deep = json.loads(deep)
runs = [json.loads(l) for l in open(runs_file)]
summary = {"runs": len(runs), "runs_passed": sum(bool(r["pass"]) for r in runs)}
res = {"scenario": scen, "timestamp": ts, "mode": mode, "ceph_git": git,
       "osd_build_marker": marker, "command": cmd, "duration_s": int(dur),
       "summary": summary, "batch_deep_fsck": deep,
       "result": "pass" if runs and summary["runs_passed"] == len(runs)
                 and deep.get("pass") in (True, None) else "fail",
       "runs": runs}
json.dump(res, open(out, "w"), indent=1)
print(f"{scen} [{mode}]: {summary['runs_passed']}/{len(runs)} runs passed, "
      f"batch deep fsck {deep.get('pass')} -> {out}", file=sys.stderr)
sys.exit(0 if res["result"] == "pass" else 1)
PY
}
