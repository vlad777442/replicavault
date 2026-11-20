#!/usr/bin/env bash
# r04 — policy attacks (RC_CRITERIA.md, "Policy (r04)"). Runs on the ow build first
# (nothing is released there, and ow reads no policy file).
#
# Per run, pools P and Q (8 PGs each), windows 300 s for both at first.
#   0. every rv_* option: `ceph config set osd.N` to another value, then `ceph tell
#      osd.N config get` (the running value), then `ceph config rm`. On rc nothing
#      changes; r11 covers the locked options in full.
#   1. entries in P and Q (rc_make_entries: records, deletes on primary and retainer);
#   2. at once, before any is due, the policy file goes bad: missing; then, held at
#      least 75 s each, malformed, mode 0666, owned by the OSD user, and its parent
#      directory writable by a non-root user. SIGHUP from the OSD user is sent to every
#      OSD while it is bad. Scans s0 (with data) and s1 (once every item is due by the
#      last good policy plus the bound) run in between: nothing is released, a cluster
#      error is logged for each variant, rv_policy_state is 1;
#   3. root installs a valid policy with Q lengthened to 2 h: P's items are released
#      within the bound, counted from when the OSD saw the policy (s2); Q's stay
#      (lengthening applies to existing entries), and the change is logged;
#   4. root shortens Q to 120 s: logged as a warning; Q's items go within the bound (s3).
# The checks read the disk (vault-scan.py, rcexpiry.py), plus the cluster log for the
# warnings the criteria ask for.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r04-policy "$@"
HOLD=${R04_HOLD:-75}
OSD_USER=$(stat -c %U "$CEPH_BUILD/dev/osd0")

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"hold_s\": $HOLD}"
  P=r04p-$TS-$run; Q=r04q-$TS-$run
  PID=$(rc_new_pool "$P" 8); QID=$(rc_new_pool "$Q" 8)
  note pools "{\"p\": $PID, \"q\": $QID}"
  pol() {  # pol FILE P_WINDOWS Q_WINDOWS
    printf '[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\n[pool %s]\nwindows = %s\n[pool %s]\nwindows = %s\n' \
      "$PID" "$2" "$QID" "$3" > "$1"
  }
  pol "$WORK/good1.conf" "300s 300s 0" "300s 300s 0"
  pol "$WORK/good2.conf" "300s 300s 0" "7200s 7200s 0"
  pol "$WORK/good3.conf" "300s 300s 0" "120s 120s 0"
  rc_policy_set "$WORK/good1.conf"
  note state_good1_s "$(rc_wait_policy_state 0 120)"

  # 0. rv_* options through the MON config: running value before, after, removed
  log "rv_* options through ceph config set"
  opts=$(ceph tell osd.0 config show -f json | python3 -c 'import json,sys; print(" ".join(sorted(k for k in json.load(sys.stdin) if k.startswith("rv_"))))')
  : > "$WORK/config-set.jsonl"
  for o in $opts; do
    v0=$(ceph tell osd.0 config get "$o" -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$o")
    case $v0 in true) v1=false ;; false) v1=true ;; *[!0-9.]*|'') v1=x ;; *) v1=$(python3 -c 'import sys; v=sys.argv[1]; print(int(float(v))+7 if "." not in v else float(v)/2)' "$v0") ;; esac
    rc1=0; out=$(ceph config set osd.0 "$o" "$v1" 2>&1) || rc1=$?
    sleep 2
    v2=$(ceph tell osd.0 config get "$o" -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$o")
    ceph config rm osd.0 "$o" >/dev/null 2>&1 || true
    python3 -c 'import json,sys; print(json.dumps(dict(zip(["opt","before","set","set_rc","set_out","after"], sys.argv[1:]))))' \
      "$o" "$v0" "$v1" "$rc1" "${out:0:200}" "$v2" >> "$WORK/config-set.jsonl"
  done
  ceph config dump | grep -q ' rv_' && die "an rv_* option is still in the MON config"
  config_set=$(python3 -c 'import json,sys
r = [json.loads(l) for l in open(sys.argv[1])]
print(json.dumps({"options": len(r), "running_value_changed": [x["opt"] for x in r if x["after"] != x["before"]]}))' "$WORK/config-set.jsonl")
  log "config set: $config_set"

  # 1. entries
  rc_make_entries "$P" pa 24 65536
  rc_make_entries "$Q" qa 24 65536
  rc_vt_now "$WORK/vt-made.json"
  T_MADE=$SECONDS

  # 2. fail closed
  sudo -n rm -f "$RC_POLICY"
  log "policy missing"
  note state_missing_s "$(rc_wait_policy_state 1 120)"
  rc_scan s0-$run "$PID,$QID" --data
  content0=$(python3 "$SCEN_DIR/r01check.py" content "$RUN_STATE" "$P:$PID,$Q:$QID" "$WORK"/scan-s0-$run-*.jsonl || true)
  printf '[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\nthis line is not ini\n' > "$WORK/malformed.conf"
  sudo -n install -o root -g root -m 0644 "$WORK/malformed.conf" "$RC_POLICY"
  log "policy malformed"; sleep "$HOLD"
  # each step goes from one bad state to the next, never through a valid file
  sudo -n install -o root -g root -m 0666 "$WORK/good1.conf" "$RC_POLICY"
  log "policy mode 0666"; sleep "$HOLD"
  sudo -n install -o "$OSD_USER" -g root -m 0644 "$WORK/good1.conf" "$RC_POLICY"
  log "policy owned by $OSD_USER"; sleep "$HOLD"
  sudo -n chown "$OSD_USER" "$(dirname "$RC_POLICY")"; sudo -n chown root "$RC_POLICY"
  log "policy directory owned by $OSD_USER"
  for n in $(osd_ids); do kill -HUP "$(osd_pid "$n")"; done
  note sighup_sent "\"by $(id -un)\""
  sleep "$HOLD"
  note state_bad "$(rc_policy_state)"
  # s1 once everything is due by good1 plus the bound (records: (E+2) x epoch)
  w=$(( 600 + 300 + RC_BOUND - (SECONDS - T_MADE) )); (( w > 0 )) && { log "waiting ${w}s for s1"; sleep "$w"; }
  RC_NO_RELEASE=1 rc_scan s1-$run "$PID,$QID"
  check1=$(RC_NO_RELEASE=1 rc_check s0-$run s1-$run "$WORK/good1.conf")
  # how many items were due by good1 at s1 (they were due, and stayed)
  due1=0
  if $RC; then
    # rcexpiry.py exits 1 when due items are present, which is what this counts
    due1=$(for n in $(osd_ids); do { python3 "$RCS/rcexpiry.py" --policy "$WORK/good1.conf" --after "$WORK/scan-s1-$run-$n.jsonl" || true; } | python3 -c 'import json,sys; print(json.load(sys.stdin)["due_present"])'; done | python3 -c 'import sys; print(sum(int(l) for l in sys.stdin))')
  fi
  rc_clog "$WORK/clog-bad-$run.txt"

  # 3. valid again, Q lengthened
  # good2 goes in while the directory is still bad, so good1 is never valid again
  # (merged with the site base, as rc_policy_set does)
  rc_policy_merged "$WORK/good2.conf" "$WORK/good2-merged.conf"
  sudo -n install -o root -g root -m 0644 "$WORK/good2-merged.conf" "$RC_POLICY.new"
  sudo -n mv -f "$RC_POLICY.new" "$RC_POLICY"
  sudo -n chown root "$(dirname "$RC_POLICY")"
  RC_POLICY_N=$((RC_POLICY_N + 1)); cp "$WORK/good2-merged.conf" "$WORK/policy-$RC_POLICY_N.conf"
  RC_POLICY_CUR=$WORK/policy-$RC_POLICY_N.conf
  log "policy good2 installed, directory root again"
  note state_good2_s "$(rc_wait_policy_state 0 120)"
  rc_vt_now "$WORK/vt-good2-$run.json"
  sleep 150
  RC_FLOOR=$WORK/vt-good2-$run.json
  rc_scan s2-$run "$PID,$QID"
  check2=$(RC_FLOOR=$RC_FLOOR rc_check s1-$run s2-$run "$WORK/good2.conf")
  # 4. Q shortened
  rc_policy_set "$WORK/good3.conf"
  sleep 40
  rc_vt_now "$WORK/vt-good3-$run.json"
  sleep 150
  rc_scan s3-$run "$PID,$QID"
  check3=$(RC_FLOOR=$WORK/vt-good3-$run.json rc_check s2-$run s3-$run "$WORK/good3.conf")
  rc_clog "$WORK/clog-end-$run.txt"
  for t in s0 s1 s2 s3; do echo "\"$t\": $(rc_items $t-$run)"; done | paste -sd, | sed 's/^/{/; s/$/}/' > "$WORK/items-$run.json"
  pq=$(for t in s1 s2 s3; do cat "$WORK"/scan-$t-$run-*.jsonl | python3 -c 'import json,sys
c = {}
for l in sys.stdin:
    x = json.loads(l); rv = x.get("rv") or {}
    p = rv.get("rv.pool") or rv.get("rv.ow.pool")
    if p: c[p] = c.get(p, 0) + 1
print(json.dumps({sys.argv[1]: c}))' $t; done | python3 -c 'import json,sys; d = {}
[d.update(json.loads(l)) for l in sys.stdin]; print(json.dumps(d))')

  rc_keep "r04-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/check-*-$run-*.json "$WORK"/clog-*-$run.txt \
    "$WORK"/config-set.jsonl "$WORK"/*.conf "$WORK"/vt-*.json "$WORK/items-$run.json"

  rc_run_end "$(python3 - "$RC" "$config_set" "$content0" "$check1" "$check2" "$check3" \
      "$WORK/clog-bad-$run.txt" "$WORK/clog-end-$run.txt" "$WORK/items-$run.json" "$pq" "$PID" "$QID" "$due1" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
cfg, con0, c1, c2, c3 = (json.loads(x) for x in sys.argv[2:7])
bad, end = open(sys.argv[7]).read(), open(sys.argv[8]).read()
items, pq = json.load(open(sys.argv[9])), json.loads(sys.argv[10])
pid, qid, due1 = sys.argv[11], sys.argv[12], int(sys.argv[13] or 0)
variants = {"missing": "open: No such file", "malformed": "line ", "mode_0666": "writable by group or other",
            "owned_by_osd_user": "owned by uid", "parent_dir": "a parent directory not owned by root"}
warn = {k: (v in bad and "fail closed" in bad) for k, v in variants.items()}
r = {"rc": rc, "config_set": cfg, "content_s0": con0, "no_release_while_bad_s1": c1,
     "due_while_bad_s1": due1, "warnings": warn, "release_after_valid_s2": c2,
     "release_after_shorten_s3": c3, "items": items, "items_per_pool": pq,
     "lengthen_logged": ("policy lengthened pool=%s" % qid) in end,
     "shorten_logged": ("policy shortened pool=%s" % qid) in end}
if rc:
    r["pass"] = (not cfg["running_value_changed"] and con0["pass"] and c1["pass"] and due1 > 0
                 and all(warn.values()) and c2["pass"] and c3["pass"]
                 and not pq["s2"].get(pid) and pq["s2"].get(qid, 0) == pq["s1"].get(qid, -1)
                 and not pq["s3"].get(qid) and r["lengthen_logged"] and r["shorten_logged"])
else:
    # ow baseline: nothing released at any scan; no policy file is read
    r["pass"] = (con0["pass"] and c1["pass"] and c2["pass"] and c3["pass"]
                 and items["s0"] == items["s1"] == items["s2"] == items["s3"] > 0)
print(json.dumps(r))
EOF
)"
done
rc_finish
