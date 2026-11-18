#!/usr/bin/env bash
# r05 — freeze (RC_CRITERIA.md, "Freeze"). Runs on the ow build first (nothing is
# released there, and ow reads no policy file).
#
# Per run, pools A and B (8 PGs each), windows 300 s.
#   1. entries in A and B (rc_make_entries), then at once a global freeze;
#   2. s0 (with data); s1 once every item is due plus the bound: nothing released;
#   3. global unfreeze with A frozen per pool: B's items go within the bound, counted
#      from when the OSDs saw the change; A's stay (s2);
#   4. unfreeze A: A's items go within the bound (s3).
# The global freeze and unfreeze are also checked in the cluster log (warnings).
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r05-freeze "$@"

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{}"
  A=r05a-$TS-$run; B=r05b-$TS-$run
  AID=$(rc_new_pool "$A" 8); BID=$(rc_new_pool "$B" 8)
  note pools "{\"a\": $AID, \"b\": $BID}"
  pol() {  # pol FILE GLOBAL_FREEZE A_FREEZE
    printf '[global]\nversion = 1\nfreeze = %s\n[default]\nwindows = 3650d 3650d 0\n[pool %s]\nwindows = 300s 300s 0\nfreeze = %s\n[pool %s]\nwindows = 300s 300s 0\n' \
      "$2" "$AID" "$3" "$BID" > "$1"
  }
  pol "$WORK/open.conf" false false
  pol "$WORK/frozen.conf" true false
  pol "$WORK/afrozen.conf" false true
  rc_policy_set "$WORK/open.conf"
  note state_open_s "$(rc_wait_policy_state 0 120)"

  rc_make_entries "$A" fa 24 65536
  rc_make_entries "$B" fb 24 65536
  T_MADE=$SECONDS
  rc_policy_set "$WORK/frozen.conf"
  sleep 40
  rc_scan s0-$run "$AID,$BID" --data
  content0=$(python3 "$SCEN_DIR/r01check.py" content "$RUN_STATE" "$A:$AID,$B:$BID" "$WORK"/scan-s0-$run-*.jsonl || true)
  w=$(( 600 + 300 + RC_BOUND - (SECONDS - T_MADE) )); (( w > 0 )) && { log "waiting ${w}s for s1"; sleep "$w"; }
  rc_scan s1-$run "$AID,$BID"
  check1=$(RC_NO_RELEASE=1 rc_check s0-$run s1-$run "$WORK/frozen.conf")
  due1=0
  if $RC; then
    # rcexpiry.py exits 1 when due items are present, which is what this counts
    due1=$(for n in $(osd_ids); do { python3 "$RCS/rcexpiry.py" --policy "$WORK/open.conf" --after "$WORK/scan-s1-$run-$n.jsonl" || true; } | python3 -c 'import json,sys; print(json.load(sys.stdin)["due_present"])'; done | python3 -c 'import sys; print(sum(int(l) for l in sys.stdin))')
  fi

  rc_policy_set "$WORK/afrozen.conf"
  sleep 40
  rc_vt_now "$WORK/vt-afrozen-$run.json"
  sleep 150
  rc_scan s2-$run "$AID,$BID"
  check2=$(RC_FLOOR=$WORK/vt-afrozen-$run.json rc_check s1-$run s2-$run "$WORK/afrozen.conf")

  rc_policy_set "$WORK/open.conf"
  sleep 40
  rc_vt_now "$WORK/vt-open-$run.json"
  sleep 150
  rc_scan s3-$run "$AID,$BID"
  check3=$(RC_FLOOR=$WORK/vt-open-$run.json rc_check s2-$run s3-$run "$WORK/open.conf")
  rc_clog "$WORK/clog-$run.txt"
  pp=$(for t in s0 s1 s2 s3; do cat "$WORK"/scan-$t-$run-*.jsonl | python3 -c 'import json,sys
c = {}
for l in sys.stdin:
    x = json.loads(l); rv = x.get("rv") or {}
    p = rv.get("rv.pool") or rv.get("rv.ow.pool")
    if p and not x.get("vname", "").startswith("rvctl_"): c[p] = c.get(p, 0) + 1
print(json.dumps({sys.argv[1]: c}))' $t; done | python3 -c 'import json,sys; d = {}
[d.update(json.loads(l)) for l in sys.stdin]; print(json.dumps(d))')

  rc_keep "r05-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/check-*-$run-*.json "$WORK/clog-$run.txt" \
    "$WORK"/*.conf "$WORK"/vt-*-$run.json

  rc_run_end "$(python3 - "$RC" "$content0" "$check1" "$check2" "$check3" "$WORK/clog-$run.txt" "$pp" "$AID" "$BID" "$due1" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
con0, c1, c2, c3 = (json.loads(x) for x in sys.argv[2:6])
clog, pp = open(sys.argv[6]).read(), json.loads(sys.argv[7])
a, b, due1 = sys.argv[8], sys.argv[9], int(sys.argv[10] or 0)
r = {"rc": rc, "content_s0": con0, "frozen_s1": c1, "due_while_frozen_s1": due1,
     "a_frozen_b_open_s2": c2, "unfrozen_s3": c3, "items_per_pool": pp,
     "freeze_logged": "policy frozen" in clog, "unfreeze_logged": "policy unfrozen" in clog}
made = pp["s0"].get(a, 0) > 0 and pp["s0"].get(b, 0) > 0
if rc:
    r["pass"] = (made and con0["pass"] and c1["pass"] and due1 > 0 and c2["pass"] and c3["pass"]
                 and pp["s2"].get(a, 0) == pp["s1"].get(a) and not pp["s2"].get(b)
                 and not pp["s3"].get(a) and r["freeze_logged"] and r["unfreeze_logged"])
else:
    r["pass"] = (made and con0["pass"] and c1["pass"] and c2["pass"] and c3["pass"]
                 and pp["s0"] == pp["s1"] == pp["s2"] == pp["s3"])
print(json.dumps(r))
EOF
)"
done
rc_finish
