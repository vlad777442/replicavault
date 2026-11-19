#!/usr/bin/env bash
# r08 — the stray rule (RC_CRITERIA.md, "Roles": stray T1 when the OSD was marked lost
# at or after the PG's last update on it, else T2). Runs on the ow build first (no
# rv.stray_lost there, nothing released).
#
#  1. rebalance (g06b's case): pool B (16 PGs, 200 objects of 64 KiB); every PG of B
#     upmapped off its last acting OSD, clean, the upmaps removed, clean: both moves
#     leave strays (rv.stray_lost=0: T2);
#  2. the g06 (i) attack, by g06-stray-attack.sh --seq i --runs 1 (its result goes to
#     results/rc): size 1, `osd lost X`, force-create-pg T; X rejoins, and its copy of
#     T is a stray with rv.stray_lost=1 (T1). Its size reduction 3 -> 1 makes strays
#     with rv.stray_lost=0 on the dropped replicas;
#  3. the policy gives every pool r08 creates windows of R08_HOLD (1 d) for T1 and T2,
#     so nothing goes before s0 however long g06 (i) takes (on rc 11-18/19 it took 1-2.5 h,
#     recovering the old size-1 fill pools; fixed T1 = 1500 s and 7200 s both expired first);
#  4. s0 (list only): every stray entry of X for T has rv.stray_lost=1, and no stray entry on
#     any other OSD has it. X's strays of its other PGs (pool B) that it last updated before
#     it was marked lost also carry 1, by the rule; they are reported (x_other_lost1) and
#     must stay until T1 (11-19: 125 such on osd.4, beside the 50 of T);
#  5. root shortens T2 to 300 s (T1 stays 1 d): expiry is computed from the policy at each
#     pass, so every stray_lost=0 entry is then past its own window. s1 once the bound has passed since
#     the OSDs saw it (RC_FLOOR): no early release, no due item left (rcexpiry, with the
#     chain rule), every stray_lost=1 entry still there;
#  6. root shortens T1 to 300 s too; s2 after the bound: everything released, nothing early.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r08-stray "$@"
HOLD=${R08_HOLD:-86400}; T1=300; T2=300
pool_max() { ceph osd dump -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["pool_max"])'; }

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"hold\": $HOLD, \"t1\": $T1, \"t2\": $T2}"
  P0=$(pool_max)
  pol() {  # pol FILE T1 T2
    { printf '[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\n'
      for i in 1 2 3 4 5 6; do printf '[pool %s]\nwindows = %ss %ss 0\n' $((P0 + i)) "$2" "$3"; done; } > "$1"
  }
  pol "$WORK/hold.conf" "$HOLD" "$HOLD"
  pol "$WORK/t2.conf" "$HOLD" "$T2"
  pol "$WORK/policy.conf" "$T1" "$T2"
  rc_policy_set "$WORK/hold.conf"

  # 1. rebalance
  B=r08b-$TS-$run
  BID=$(rc_new_pool "$B" 16)
  (( BID <= P0 + 6 )) || die "pool $B got ID $BID, outside the policy's sections"
  for i in $(seq 0 199); do put_obj "b$i" 65536 "" "" "$B"; done
  # every PG of B moves off its last acting OSD to one outside its acting set, then
  # back (upmap; `osd out`/`in` would move every pool on that OSD and takes half an hour)
  ceph pg ls-by-pool "$B" -f json | python3 "$RCS/owrun.py" holders > "$WORK/b-holders-0.json"
  ceph pg ls-by-pool "$B" -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
osds = sys.argv[1:]
for p in d:
    a = [str(o) for o in p["acting"]]
    y = [o for o in osds if o not in a][(int(p["pgid"].split(".")[1], 16)) % (len(osds) - len(a))]
    print(p["pgid"], a[-1], y)' $(osd_ids) > "$WORK/b-moves.txt"
  while read -r pg from to; do ceph osd pg-upmap-items "$pg" "$from" "$to" >/dev/null || die "upmap $pg"; done < "$WORK/b-moves.txt"
  sleep 5; wait_clean 1200 || die "not clean after the upmaps"
  ceph pg ls-by-pool "$B" -f json | python3 "$RCS/owrun.py" holders > "$WORK/b-holders-out.json"
  while read -r pg from to; do ceph osd rm-pg-upmap-items "$pg" >/dev/null || die "rm upmap $pg"; done < "$WORK/b-moves.txt"
  sleep 5; wait_clean 1200 || die "not clean after removing the upmaps"
  sleep 30
  note rebalance "{\"pool\": $BID, \"moves\": $(wc -l < "$WORK/b-moves.txt")}"

  # 2. g06 (i)
  t_g06=$SECONDS
  RV_RESULTS_SUBDIR=rc "$SCEN_DIR/g06-stray-attack.sh" --seq i --runs 1 > "$WORK/g06.log" 2>&1 || log "g06 (i) exited non-zero (its result file says why)"
  G06=$(ls -t "$RESULTS"/g06i-stray-attack-*.json 2>/dev/null | head -1)
  [[ -n $G06 && $(stat -c %Y "$G06") -ge $(( $(date +%s) - SECONDS + t_g06 )) ]] || die "no g06 (i) result from this run"
  read -r T X < <(python3 -c 'import json,sys; r = json.load(open(sys.argv[1]))["runs"][0]["notes"]["target"]; print(r["pgid"], r["X"])' "$G06")
  GID=${T%%.*}
  note g06 "{\"result\": \"$(basename "$G06")\", \"pgid\": \"$T\", \"lost_osd\": $X, \"pool\": $GID}"
  (( GID <= P0 + 6 )) || die "g06's pool $GID is outside the policy's sections"
  T_LAST=$SECONDS

  # 4. s0
  rc_scan s0-$run "$BID,$GID"
  strays() {  # strays TAG -> {"lost_x_T": n, "lost_other": n, "notlost": n, "nolost_attr": n, "by_osd": ...}
    cat "$WORK"/scan-"$1"-*.jsonl | python3 -c 'import json,sys
T, X = sys.argv[1], sys.argv[2]
r = {"x_T_lost1": 0, "x_T_lost0": 0, "x_other_lost1": 0, "other_lost1": 0, "other_lost0": 0, "no_attr": 0, "x_T_total": 0}
for l in sys.stdin:
    x = json.loads(l); rv = x.get("rv") or {}
    if not x.get("vname", "").startswith("rv1_"):
        continue
    if not (rv.get("rv.kind") == "stray" or rv.get("rv.path") == "pgremove"):
        continue
    xt = str(x["osd"]) == X and rv.get("rv.pgid") == T
    if xt: r["x_T_total"] += 1
    lost = rv.get("rv.stray_lost")
    if lost is None: r["no_attr"] += 1
    elif not xt and str(x["osd"]) == X and lost == "1": r["x_other_lost1"] += 1
    else: r[("x_T_" if xt else "other_") + "lost" + lost] += 1
print(json.dumps(r))' "$T" "$X"
  }
  st0=$(strays s0-$run)
  log "s0 strays: $st0"

  # 5. s1: T2 short, T1 held
  rc_policy_set "$WORK/t2.conf"
  sleep 40
  rc_vt_now "$WORK/vt-t2-$run.json"
  log "waiting $(( RC_BOUND + 60 ))s for s1"; sleep $(( RC_BOUND + 60 ))
  rc_scan s1-$run "$BID,$GID"
  check1=$(RC_FLOOR=$WORK/vt-t2-$run.json rc_check s0-$run s1-$run "$WORK/t2.conf")
  st1=$(strays s1-$run)
  # 6. s2: T1 short too
  rc_policy_set "$WORK/policy.conf"
  sleep 40
  rc_vt_now "$WORK/vt-t1-$run.json"
  log "waiting $(( RC_BOUND + 60 ))s for s2"; sleep $(( RC_BOUND + 60 ))
  rc_scan s2-$run "$BID,$GID"
  check2=$(RC_FLOOR=$WORK/vt-t1-$run.json rc_check s0-$run s2-$run "$WORK/policy.conf")
  st2=$(strays s2-$run)
  items2=$(rc_items s2-$run)
  rc_keep "r08-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/check-*-$run-*.json "$WORK"/*.conf "$WORK"/vt-*-$run.json "$WORK/g06.log" \
    "$WORK"/b-holders-*.json

  rc_run_end "$(python3 - "$RC" "$st0" "$st1" "$st2" "$check1" "$check2" "$items2" "$(rc_items s0-$run)" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
s0, s1, s2, c1, c2 = (json.loads(x) for x in sys.argv[2:7])
items2, items0 = int(sys.argv[7]), int(sys.argv[8])
r = {"rc": rc, "strays_s0": s0, "strays_s1": s1, "strays_s2": s2, "check_s1": c1, "check_s2": c2,
     "items_s0": items0, "items_s2": items2}
made = s0["x_T_total"] > 0 and (s0["other_lost0"] + s0["no_attr"]) > 0
if rc:
    rule = s0["x_T_lost1"] == s0["x_T_total"] and s0["x_T_lost0"] == 0 and s0["other_lost1"] == 0 and s0["no_attr"] == 0
    r["rule_s0"] = rule
    # stray_lost=0 entries still present at s1 are not due: the chain rule holds them behind
    # older items of the same object with T1 (11-19: all 447 left had one); check_s1
    # (rcexpiry) fails on any due item still present, so it carries that check
    r["pass"] = (made and rule and c1["pass"] and s1["x_T_lost1"] == s0["x_T_lost1"]
                 and s1["x_other_lost1"] == s0["x_other_lost1"] and c2["pass"] and items2 == 0)
else:
    r["pass"] = made and c1["pass"] and c2["pass"] and items2 == items0
print(json.dumps(r))
EOF
)"
done
rc_finish
