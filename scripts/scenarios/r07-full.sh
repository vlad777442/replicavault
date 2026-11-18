#!/usr/bin/env bash
# r07 — FULL cluster (RC_CRITERIA.md, "Fail-closed"; design section 5.2). Runs on the ow
# build first: nothing is released there, so the way out does not work on ow (that is
# the baseline), and the ratios are put back at the end either way.
#
# Per run, pools V (8 PGs), L (8 PGs) and S (4 PGs, with a pool snapshot); windows 1 d.
#  1. L: 64 objects of 1 MiB (o0..o63) and 32 of 1 MiB to delete later (d0..d31); S: 16
#     objects of 1 MiB, then `mksnap`; used_0 per OSD;
#  2. V: 1536 objects of 4 MiB (6 GiB), deleted: vault entries; used_1 per OSD, so V's
#     vault bytes are v = used_1 - used_0;
#  3. the full ratio goes between the highest used_0 and the highest used_1 fraction
#     (nearfull and backfillfull just below): the cluster is FULL only because of
#     vault bytes. The policy's vault_warn_ratio (R07_WARN, 0.005) is below V's vault share
#     on every OSD, so the vault warning fires;
#  4. scan s0; while FULL, with FULL_TRY (r07ops.py), allocated bytes (BlueStore perf)
#     summed over the OSDs before and after each group:
#       deletes d0..d31: admitted, retained zero-copy (rv.mode=rename), no allocation;
#       deletes of S's objects (live snapshot: copy fallback): admitted, allocate;
#       overwrites of o0..o31 (64 KiB at 0, no growth): admitted, allocate (redirect);
#       appends to o32..o63 and new objects: refused (ENOSPC), as on vanilla;
#  5. scan s1: nothing released (nothing is due; fullness never enters the decision);
#  6. the way out: root shortens V's windows to 60 s. Release frees V's entries and the
#     cluster leaves FULL (waited up to R07_OUT_TIMEOUT s); scan s2: nothing early,
#     everything due released within the bound (from when the OSDs saw the change).
# Not covered here: a replica that reaches ENOSPC (the device itself full, past the
# failsafe ratio). Lowered ratios cannot make BlueStore's allocator fail; that needs
# a real full device (notes/rc/phase3.md).
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r07-full "$@"
NV=${R07_V:-1536}
# below V's vault share on every OSD (0.7-3.4 % of 106 GiB on 11-18, once the large
# release had emptied the older vault; 0.05 only fired while that vault was there)
WARN=${R07_WARN:-0.005}
OUT_TIMEOUT=${R07_OUT_TIMEOUT:-1200}
read -r FULL0 BFULL0 NFULL0 < <(ceph osd dump -f json | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["full_ratio"], d["backfillfull_ratio"], d["nearfull_ratio"])')
restore_ratios() {
  ceph osd set-nearfull-ratio "$NFULL0" >/dev/null 2>&1
  ceph osd set-backfillfull-ratio "$BFULL0" >/dev/null 2>&1
  ceph osd set-full-ratio "$FULL0" >/dev/null 2>&1
}
trap 'restore_ratios; ceph osd unset noout >/dev/null 2>&1 || true
      [[ -n ${SCEN_FINISHED:-} || ! -s $RUNS_FILE ]] || cp "$RUNS_FILE" "${OUT%.json}.partial.jsonl"
      rv_rm_work "$WORK"' EXIT

osd_used_all() {  # -> {"osd": [used, total]}
  ceph osd df -f json | python3 -c 'import json,sys
print(json.dumps({str(n["id"]): [n["kb_used"] * 1024, n["kb"] * 1024] for n in json.load(sys.stdin)["nodes"]}))'
}
alloc_sum() {
  local n s=0 v
  for n in $(osd_ids); do
    v=$(ceph tell "osd.$n" perf dump bluestore -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["bluestore"]["allocated"])')
    s=$((s + v))
  done
  echo $s
}
is_full() { ceph health detail 2>/dev/null | grep -q OSD_FULL; }
names() { python3 -c 'import sys; print(",".join("%s%d" % (sys.argv[1], i) for i in range(int(sys.argv[2]), int(sys.argv[3]))))' "$@"; }
op() {  # op OP POOL NAMES [LEN] -> JSON with alloc_delta
  local a0 a1 r
  a0=$(alloc_sum)
  r=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r07ops.py" "$1" --pool "$2" --names "$3" --len "${4:-65536}")
  sleep 5
  a1=$(alloc_sum)
  python3 -c 'import json,sys; r = json.loads(sys.argv[1]); r.pop("results"); r["alloc_delta"] = int(sys.argv[3]) - int(sys.argv[2]); print(json.dumps(r))' "$r" "$a0" "$a1"
}

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"v_objects\": $NV, \"ratios_before\": [$FULL0, $BFULL0, $NFULL0]}"
  V=r07v-$TS-$run; L=r07l-$TS-$run; S=r07s-$TS-$run
  VID=$(rc_new_pool "$V" 8); LID=$(rc_new_pool "$L" 8); SID=$(rc_new_pool "$S" 4)
  note pools "{\"v\": $VID, \"l\": $LID, \"s\": $SID}"
  pol() {  # pol FILE V_WINDOWS
    printf '[global]\nversion = 1\nvault_warn_ratio = %s\n[default]\nwindows = 3650d 3650d 0\n[pool %s]\nwindows = %s\n[pool %s]\nwindows = 1d 1d 0\n[pool %s]\nwindows = 1d 1d 0\n' \
      "$WARN" "$VID" "$2" "$LID" "$SID" > "$1"
  }
  pol "$WORK/day.conf" "1d 1d 0"
  pol "$WORK/short.conf" "60s 60s 0"
  rc_policy_set "$WORK/day.conf"

  # 1-2
  for i in $(seq 0 63); do put_obj "o$i" 1048576 "" "" "$L"; done
  for i in $(seq 0 31); do put_obj "d$i" 1048576 "" "" "$L"; done
  for i in $(seq 0 15); do put_obj "s$i" 1048576 "" "" "$S"; done
  rados -p "$S" mksnap snap1 >/dev/null || die "mksnap"
  sleep 10
  osd_used_all > "$WORK/used0.json"
  vw=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" write --pool "$V" --prefix v --count "$NV" --size 4194304) || die "write V: $vw"
  note v_write "$vw"
  rados -p "$V" ls | while read -r o; do echo "$o"; done > "$WORK/vnames.txt"
  CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r07ops.py" rm --pool "$V" --names "$(paste -sd, "$WORK/vnames.txt")" --timeout 600 > "$WORK/vrm.json"
  note v_delete "$(python3 -c 'import json,sys; r = json.load(open(sys.argv[1])); r.pop("results"); print(json.dumps(r))' "$WORK/vrm.json")"
  wait_clean 600 || die "not clean after V"
  sleep 30
  osd_used_all > "$WORK/used1.json"

  # 3. the full ratio between max used_0 and max used_1
  read -r R A M < <(python3 - "$WORK/used0.json" "$WORK/used1.json" <<'EOF'
import json, sys
u0, u1 = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
a = max(v[0] / v[1] for v in u0.values())
m = max(v[0] / v[1] for v in u1.values())
print(round((a + m) / 2, 4), round(a, 4), round(m, 4))
EOF
)
  note ratios "{\"full\": $R, \"max_used0\": $A, \"max_used1\": $M}"
  python3 -c 'import sys; sys.exit(0 if float(sys.argv[2]) - float(sys.argv[1]) > 0.004 else 1)' "$A" "$M" \
    || die "V's vault bytes do not separate the ratios (max used0 $A, used1 $M)"
  ceph osd set-nearfull-ratio "$(python3 -c "print(round($R - 0.02, 4))")" >/dev/null
  ceph osd set-backfillfull-ratio "$(python3 -c "print(round($R - 0.01, 4))")" >/dev/null
  ceph osd set-full-ratio "$R" >/dev/null
  t0=$SECONDS; until is_full || (( SECONDS - t0 > 300 )); do sleep 5; done
  is_full || die "the cluster did not become FULL at ratio $R"
  note full_after_s "$((SECONDS - t0))"
  ceph health detail > "$WORK/health-full.txt" 2>&1

  # 4. s0, then the ops while FULL
  RC_NO_RELEASE=1 rc_scan s0-$run "$VID,$LID,$SID" --data
  is_full || log "WARNING: not FULL after s0"
  o_del=$(op rm "$L" "$(names d 0 32)")
  o_snap=$(op rm "$S" "$(names s 0 16)")
  o_ow=$(op overwrite "$L" "$(names o 0 32)")
  o_app=$(op append "$L" "$(names o 32 64)")
  o_new=$(op create "$L" "$(names n 0 16)")
  note ops "{\"delete\": $o_del, \"delete_snap\": $o_snap, \"overwrite\": $o_ow, \"append\": $o_app, \"create\": $o_new}"
  full_during=$(is_full && echo true || echo false)

  # 5. s1: nothing released while FULL
  rc_scan s1-$run "$VID,$LID,$SID"
  check1=$(RC_NO_RELEASE=1 rc_check s0-$run s1-$run "$WORK/day.conf")
  modes=$(cat "$WORK"/scan-s1-$run-*.jsonl | python3 -c 'import json,sys
m = {}
for l in sys.stdin:
    x = json.loads(l); rv = x.get("rv") or {}
    if x.get("vname", "").startswith("rv1_") and rv.get("rv.pool") in sys.argv[1:]:
        k = "%s:%s" % (rv["rv.pool"], rv.get("rv.mode"))
        m[k] = m.get(k, 0) + 1
print(json.dumps(m))' "$LID" "$SID")
  rc_clog "$WORK/clog-full-$run.txt"

  # 6. the way out
  rc_policy_set "$WORK/short.conf"
  sleep 40
  rc_vt_now "$WORK/vt-short-$run.json"
  t0=$SECONDS; until ! is_full || (( SECONDS - t0 > OUT_TIMEOUT )); do sleep 10; done
  left_full=$(is_full && echo false || echo true)
  note way_out "{\"left_full\": $left_full, \"seconds\": $((SECONDS - t0))}"
  osd_used_all > "$WORK/used2.json"
  restore_ratios
  sleep 120
  rc_scan s2-$run "$VID,$LID,$SID"
  check2=$(RC_FLOOR=$WORK/vt-short-$run.json rc_check s1-$run s2-$run "$WORK/short.conf")
  rc_keep "r07-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/check-*-$run-*.json "$WORK"/used*.json \
    "$WORK/health-full.txt" "$WORK/clog-full-$run.txt" "$WORK"/*.conf

  rc_run_end "$(python3 - "$RC" "$o_del" "$o_snap" "$o_ow" "$o_app" "$o_new" "$check1" "$check2" "$modes" \
      "$left_full" "$full_during" "$WORK/clog-full-$run.txt" "$LID" "$SID" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
dl, sn, ow, ap, nw, c1, c2, modes = (json.loads(x) for x in sys.argv[2:10])
left_full, full_during = sys.argv[10] == "true", sys.argv[11] == "true"
clog, lid, sid = open(sys.argv[12]).read(), sys.argv[13], sys.argv[14]
AU = 65536 * 64   # slack for metadata
r = {"rc": rc, "ops": {"delete": dl, "delete_snap": sn, "overwrite": ow, "append": ap, "create": nw},
     "full_during_ops": full_during, "entry_modes": modes, "no_release_s1": c1,
     "way_out": {"left_full": left_full, "check_s2": c2},
     "vault_warning": "replicavault: vault holds" in clog}
r["matrix"] = {
    "deletes_admitted_zero_copy": dl["ok"] == 32 and dl["alloc_delta"] <= AU and modes.get(lid + ":rename", 0) >= 32,
    "copy_fallback_admitted": sn["ok"] == 16,
    "overwrite_admitted": ow["ok"] == 32,
    "growing_refused": ap["ok"] == 0 and nw["ok"] == 0 and ap["enospc"] + nw["enospc"] == 48,
}
ok = full_during and all(r["matrix"].values()) and c1["pass"]
if rc:
    r["pass"] = ok and left_full and c2["pass"] and r["vault_warning"]
else:
    # ow: nothing is released, so the way out cannot work (baseline); s2 must still show no release
    r["pass"] = ok and c2["pass"] and not left_full
print(json.dumps(r))
EOF
)"
done
rc_finish
