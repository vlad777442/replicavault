#!/usr/bin/env bash
# g06b — what does stray retention (pgd 01d1398, the Loop A fail-safe) cost on a normal
# rebalance? (Vlad's g06 decision 4; notes/pgd/stray-retention.md.)
#
#   g06b-stray-cost.sh [--runs N]
#
# Each run: a healthy size-3 pool g06b-<ts>-r<run> (G06B_PGS PGs, G06B_COUNT gpool.py
# objects, mixed sizes 4 KiB-16 MiB, xattrs and omap, client-side digests). Then
#   out: `ceph osd out X` (X = osd.(run-1) mod #OSDs); wait clean and until no OSD holds
#        a stray PG (every OSD's num_pgs equals the PGs it is up/acting for);
#   in:  `ceph osd in X`; the same wait (data moves back; the interim holders' copies
#        become strays in turn).
# The acting sets are recorded before, after out and after in. Check: every OSD
# stopped in turn and its vault scanned (vault-scan.py --vault-digests); g06bcheck.py
# requires, on the pgd build, an intact vault entry (rv.reason=stray, data, xattr and
# omap digests equal to the client's) for every object on every OSD that left a PG's
# acting set in each step, and reports vault bytes and entries as a fraction of the
# bytes the step moved. Vanilla: no vault entry of the pool, read-back intact.
# The pool is removed at the end of the run; its vault entries stay (no reclaimer).
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
RUNS=5
scenario_init g06b-stray-cost "$@"
G06B_PGS=${G06B_PGS:-32}
G06B_COUNT=${G06B_COUNT:-1500}
CHECK=$SCEN_DIR/g06bcheck.py
case $MODE in
  vanilla) CMODE=vanilla ;;
  pgd*) CMODE=pgd ;;
  *) die "g06b runs on vanilla or pgd builds, not $MODE" ;;
esac

g06b_restore() {
  local n
  ceph osd unset noout >/dev/null 2>&1 || true
  for n in $(osd_ids); do ceph osd in "$n" >/dev/null 2>&1 || true; done
}
trap 'g06b_restore; [[ -n ${SCEN_FINISHED:-} || ! -s $RUNS_FILE ]] || cp "$RUNS_FILE" "${OUT%.json}.partial.jsonl"; rv_rm_work "$WORK"' EXIT

# strays_left -> number of OSDs holding more PGs than they are up/acting for (any pool)
strays_left() {
  local n expect have bad=0
  expect=$(ceph pg ls -f json | python3 -c 'import collections,json,sys
c = collections.Counter()
for p in json.load(sys.stdin)["pg_stats"]:
    for o in set(p["up"]) | set(p["acting"]):
        c[o] += 1
print(json.dumps(c))')
  for n in $(osd_ids); do
    have=$(osd_num_pgs "$n")
    [[ $have == $(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get(sys.argv[2], 0))' "$expect" "$n") ]] \
      || bad=$((bad + 1))
  done
  echo "$bad"
}

# settle STEP: wait clean, then until no OSD holds a stray PG; notes the time
settle() {
  local step=$1 t0=$SECONDS k
  wait_clean 1800 || log "not clean after $step"
  local t_clean=$((SECONDS - t0))
  for k in $(seq 1 300); do [[ $(strays_left) == 0 ]] && break; sleep 2; done
  note "settle_$step" "{\"clean_s\": $t_clean, \"strays_gone_s\": $((SECONDS - t0)), \"strays_left\": $(strays_left)}"
}

osd_used_kb() { ceph osd df -f json | python3 -c 'import json,sys
print([n["kb_used"] for n in json.load(sys.stdin)["nodes"] if n["id"] == int(sys.argv[1])][0])' "$1"; }

g06b_scan() {  # g06b_scan OUT: every OSD stopped in turn, vault entries with digests
  local out=$1 n
  : > "$out"
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    kill_osd "$n" TERM >/dev/null 2>&1
    python3 "$SCEN_DIR/../vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" \
      "$n" "$WORK/mnt$n" --vault-digests >> "$out" || log "scan of osd.$n failed"
    restart_osd "$n" >/dev/null 2>&1 || die "osd.$n failed to restart after scan"
  done
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || true
}

mkdir -p "$RESULTS/logs"
NOSD=$(osd_ids | wc -l)
for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"pgs\": $G06B_PGS, \"objects\": $G06B_COUNT}"
  rv_require_cluster
  P=g06b-$TS-r$RUN
  X=$(( (RUN - 1) % NOSD ))
  SINCE=$(date +%s)
  ceph osd pool create "$P" "$G06B_PGS" "$G06B_PGS" replicated >/dev/null || die "create $P"
  ceph osd pool set "$P" pg_autoscale_mode off >/dev/null
  ceph osd pool set "$P" size 3 >/dev/null
  ceph osd pool set "$P" min_size 2 >/dev/null
  ceph osd pool application enable "$P" rados >/dev/null
  wait_clean 600 || die "$P not clean after create"
  PID=$(pool_id_of "$P")
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$G06B_COUNT" --seed "$((900 + RUN))" \
    --out "$WORK/client.jsonl" || die "write"
  settle write
  ceph pg ls-by-pool "$P" -f json > "$WORK/acting-before.json"
  note x "$X"
  note x_used_kb_before "$(osd_used_kb "$X")"

  T0=$SECONDS
  ceph osd out "$X" >/dev/null
  settle out
  note out_total_s "$((SECONDS - T0))"
  ceph pg ls-by-pool "$P" -f json > "$WORK/acting-out.json"
  note x_used_kb_after_out "$(osd_used_kb "$X")"
  note x_num_pgs_after_out "$(osd_num_pgs "$X")"

  T0=$SECONDS
  ceph osd in "$X" >/dev/null
  settle in
  note in_total_s "$((SECONDS - T0))"
  ceph pg ls-by-pool "$P" -f json > "$WORK/acting-in.json"
  note x_used_kb_after_in "$(osd_used_kb "$X")"
  note pgremove_vaulted_log_lines "$(n=0; for o in $(osd_ids); do
      c=$(tail -c +"$(( $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], 0))' "$WORK/offsets-$RUN.json" "$o") + 1 ))" \
        "$CEPH_BUILD/out/osd.$o.log" | grep -c "replicavault: vaulted pool=$PID .*path=pgremove" || true)
      n=$((n + c)); done; echo "$n")"

  python3 "$SCEN_DIR/g06check.py" live --pool "$P" --client "$WORK/client.jsonl" --out "$WORK/live.jsonl" \
    || log "live read failed"
  g06b_scan "$WORK/scan.jsonl"
  python3 - "$WORK/scan.jsonl" "$PID" "$RESULTS/logs/g06b-$TS-r$RUN-scan.jsonl" <<'EOF'
import json, sys
scan, pid, out = sys.argv[1:4]
with open(out, "w") as f:   # keep the pool's entries only: the vault grows run to run
    for l in open(scan):
        r = json.loads(l)
        if r.get("rv", {}).get("rv.pool") == pid or "error" in r:
            f.write(l)
EOF
  check=$(python3 "$CHECK" --client "$WORK/client.jsonl" --scan "$WORK/scan.jsonl" --live "$WORK/live.jsonl" \
            --pool-id "$PID" --since "$SINCE" --mode "$CMODE" \
            --acting before="$WORK/acting-before.json" --acting out="$WORK/acting-out.json" \
            --acting in="$WORK/acting-in.json") || true
  [[ -n $check ]] || check='{"pass": false, "error": "checker failed"}'

  ceph osd pool rm "$P" "$P" --yes-i-really-really-mean-it >/dev/null || log "pool rm $P failed"
  g06b_restore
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
       "health_after": json.loads(health), "pass": check.get("pass")}
open(runs_file, "a").write(json.dumps(rec) + "\n")
s = " | ".join("%s: %s/%s intact, vault %.3f of %d moved bytes" % (
    st["step"], st["found_intact"], st["expected_entries"], st["vault_fraction_of_moved_bytes"] or 0,
    st["moved_bytes"]) for st in check.get("steps", []))
print("run %s: pass=%s  %s" % (run, rec["pass"], s), file=sys.stderr)
EOF
done

SCEN_FINISHED=1
python3 - "$RUNS_FILE" "$OUT" "$SCENARIO" "$TS" "$MODE" "$CEPH_GIT" "$SCEN_CMD" "$((SECONDS - SCEN_START))" \
         "$(cat "$CEPH_BUILD/bin/ceph-osd.build" 2>/dev/null)" <<'EOF'
import json, sys
runs_file, out, scen, ts, mode, git, cmd, dur, marker = sys.argv[1:10]
runs = [json.loads(l) for l in open(runs_file)]
steps = {}
for r in runs:
    for st in r["check"].get("steps", []):
        s = steps.setdefault(st["step"], {"moved_bytes": 0, "vault_bytes": 0, "vault_entries": 0,
                                          "expected_entries": 0, "found_intact": 0})
        for k in s:
            s[k] += st.get(k, 0)
for s in steps.values():
    s["vault_fraction_of_moved_bytes"] = round(s["vault_bytes"] / s["moved_bytes"], 4) if s["moved_bytes"] else None
res = {"scenario": scen, "timestamp": ts, "mode": mode, "ceph_git": git, "osd_build_marker": marker,
       "command": cmd, "duration_s": int(dur),
       "summary": {"runs": len(runs), "passed": sum(1 for r in runs if r["pass"]), "steps": steps},
       "runs": runs}
json.dump(res, open(out, "w"), indent=1)
print(f"{scen} [{mode}]: {res['summary']} -> {out}", file=sys.stderr)
EOF
