#!/usr/bin/env bash
# r06 — SIGKILL mid-release (RC_CRITERIA.md, "Crash"; at least 10 runs on rc, the kill
# landing mid-release in at least 5). Built like o06 and z01. Runs on ow first, where
# nothing is released: there the trigger times out and the kill lands outside any
# release (the baseline checks the script and that nothing is released).
#
# Per run, on target OSD X (rotating over the OSDs):
#  1. pools C (control, 32 PGs, so every OSD holds C entries: with 8, osd.1 held none on
#     11-18; [default] windows, never due in the run), W (16 PGs) and
#     R (8 PGs); W and R get windows 60 s; C gets records and deletes
#     (rc_make_entries), W 2000 objects and R 3000 objects of 16 KiB (r06ops.py);
#  2. in a new epoch, 4 KiB at offset 0 of every W object (thousands of records), and R
#     is deleted (retired collections on every holder);
#  3. s0: offline scan of X (list only);
#  4. X restarted; SIGKILL X once its log shows the K-th committed release line
#     ("released path=release_<kind>", logged from the commit callback) of kind
#     retired (odd runs) or record (even runs); K varies per run;
#  5. s1: offline scan of X at once. "Landed mid-release" (RC_CRITERIA.md): at least
#     one release line before the kill, and items of that kind still on X in s1;
#  6. X restarted: its BlueStore rebuilds allocations from the onodes after the unclean
#     stop (the scan's mount, or the OSD's, whichever mounts first; both are recorded);
#     release resumes; wait until every item of W and R is due plus 3 min on X's clock;
#  7. fill X through a size-1 pool F upmapped to it (rados bench, R06_FILL_GIB); F gets
#     windows 60 s and is deleted at the end of the run (on ow: kept, as in o06);
#  8. stop X: free-dump, fsck (R06_FSCK: deep, the default, or quick), qfsck, s2 (scan
#     with data), r06check.py (no retained item and no sampled live object of C or W
#     on the persisted free list); restart X;
#  9. rcexpiry s0 -> s2 on X: nothing early (C's items are never due), everything due
#     released within the bound; every C entry on X matches the client checksums.
#
#   r06-crash-release.sh [--runs N]     (default 10)
source "$(dirname "$0")/rcommon.sh"
RUNS=10
rc_init r06-crash-release "$@"
FILL_GIB=${R06_FILL_GIB:-8}
FSCK=${R06_FSCK:-deep}
NW=${R06_W:-2000}; NR=${R06_R:-3000}
OBJ=$((4 * 1024 * 1024))
# R06_OSDS: the target OSDs in turn (default: every OSD). 11-18: the make-up runs avoid osd.1, at 87 %,
# which the 8 GiB fill would take to FULL
if [[ -n ${R06_OSDS:-} ]]; then read -r -a OSDS <<<"${R06_OSDS//,/ }"; else mapfile -t OSDS < <(osd_ids); fi
SHORT_POOLS=""

osd_used() {
  ceph osd df -f json | python3 -c 'import json,sys
n=[x for x in json.load(sys.stdin)["nodes"] if x["id"]==int(sys.argv[1])][0]
print(n["kb_used"]*1024, n["kb"]*1024)' "$1"
}
write_policy() {
  { printf '[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\n'
    for p in $SHORT_POOLS; do printf '[pool %s]\nwindows = 60s 60s 0\n' "$p"; done; } > "$WORK/policy.conf"
  rc_policy_set "$WORK/policy.conf"
}
# release lines of KIND in X's log after byte offset OFF
rel_lines() { tail -c +"$(( $3 + 1 ))" "$CEPH_BUILD/out/osd.$1.log" | grep -c "released path=release_$2 " || true; }

for run in $(seq 1 "$RUNS"); do
  X=${OSDS[$(( (run - 1) % ${#OSDS[@]} ))]}
  KIND=$( (( run % 2 )) && echo retired || echo record )
  K=$(( 1 + (run * 13) % 40 ))
  run_begin "$run" "{\"osd\": $X, \"trigger_kind\": \"$KIND\", \"trigger_k\": $K, \"fill_gib\": $FILL_GIB, \"fsck\": \"$FSCK\", \"w\": $NW, \"r\": $NR}"
  C=r06c-$TS-$run; W=r06w-$TS-$run; R=r06r-$TS-$run; F=r06f-$TS-$run
  CID=$(rc_new_pool "$C" 32); WID=$(rc_new_pool "$W" 16); RID=$(rc_new_pool "$R" 8)
  ceph osd pool create "$F" 32 32 replicated --size 1 --yes-i-really-mean-it >/dev/null || die "create $F"
  ceph osd pool set "$F" pg_autoscale_mode off >/dev/null
  ceph osd pool set "$F" min_size 1 >/dev/null
  ceph osd pool application enable "$F" rados >/dev/null
  FID=$(pool_id_of "$F")
  for s in $(seq 0 31); do ceph osd pg-upmap "$(printf '%d.%x' "$FID" "$s")" "$X" >/dev/null; done
  wait_clean 600 || die "pools not clean"
  note pools "{\"c\": $CID, \"w\": $WID, \"r\": $RID, \"f\": $FID}"
  SHORT_POOLS="$SHORT_POOLS $WID $RID $FID"
  write_policy

  # 1-2. entries
  rc_make_entries "$C" c 96 65536
  wr=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" write --pool "$W" --prefix w --count "$NW" --size 16384) || die "write W: $wr"
  rr=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" write --pool "$R" --prefix r --count "$NR" --size 16384) || die "write R: $rr"
  note writes "{\"w\": $wr, \"r\": $rr}"
  E=$(rc_wait_new_epoch)
  note epochs "$E"
  ow=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" overwrite --pool "$W" --prefix w --count "$NW" --len 4096) || die "overwrite W: $ow"
  note overwrite "$ow"
  ceph osd pool rm "$R" "$R" --yes-i-really-really-mean-it >/dev/null || die "pool rm $R"
  sleep 20

  # 3. s0
  RC_SCAN_OSDS=$X rc_scan s0-$run "$CID,$WID,$RID"
  note items_s0 "$(rc_items s0-$run)"

  # 4. the kill (rc_scan restarted X): the K-th committed release line of KIND
  off=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
  t0=$SECONDS; got=0
  while (( SECONDS - t0 < ${R06_TRIGGER_TIMEOUT:-1200} )); do
    got=$(rel_lines "$X" "$KIND" "$off")
    (( got >= K )) && break
    sleep 0.2
  done
  ceph osd set noout >/dev/null
  kill_osd "$X" KILL
  kill_at=$((SECONDS - t0))
  lines_before=$(rel_lines "$X" "$KIND" "$off"); all_before=$(rel_lines "$X" '[a-z]*' "$off")
  note kill "{\"at_s\": $kill_at, \"trigger_lines\": $got, \"kind_lines_before_kill\": $lines_before, \"release_lines_before_kill\": $all_before}"

  # 5. s1 at once (rc_scan restarts X afterwards: step 6)
  koff=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
  RC_SCAN_OSDS=$X rc_scan s1-$run "$CID,$WID,$RID"
  left=$(python3 - "$WORK/scan-s1-$run-$X.jsonl" "$KIND" "$WID" "$RID" <<'EOF'
import json, sys
kind, wid, rid = sys.argv[2], sys.argv[3], int(sys.argv[4])
n = 0
for l in open(sys.argv[1]):
    x = json.loads(l)
    if kind == "retired" and x.get("kind") == "retired_object" and x["pool"] == rid:
        n += 1
    if kind == "record" and x.get("vname", "").startswith("rvow1_") and x["rv"].get("rv.ow.pool") == wid:
        n += 1
print(n)
EOF
)
  landed=$(( lines_before >= 1 && left >= 1 ))
  rebuild=$(python3 - "$WORK/scan-s1-$run-$X.err" "$CEPH_BUILD/out/osd.$X.log" "$koff" <<'EOF'
import json, sys
s = open(sys.argv[1], errors="replace").read()
f = open(sys.argv[2], "rb"); f.seek(int(sys.argv[3])); o = f.read().decode(errors="replace")
def done(t):
    d = [l for l in t.splitlines() if "Allocation Recovery was completed" in l]
    return d[-1].split("read_allocation_from_drive_on_startup")[-1].strip()[:200] if d else None
print(json.dumps({"scan_mount": {"full_recovery_from_onodes": "Run Full Recovery from ONodes" in s, "completed": done(s)},
                  "osd_restart": {"full_recovery_from_onodes": "Run Full Recovery from ONodes" in o, "completed": done(o)}}))
EOF
)
  note landed "{\"mid_release\": $landed, \"kind_items_left_s1\": $left}"
  note rebuild "$rebuild"

  # 6. release resumes; wait until W's records are due (epoch + 2) plus 3 min, on X
  if $RC; then
    rc_clocks "$WORK/clock-x.json"
    w=$(python3 -c 'import json,sys,math
c = json.load(open(sys.argv[1]))[sys.argv[2]]; e = json.loads(sys.argv[3])[sys.argv[2]]
print(max(0, math.ceil(((e + 2) * c["epoch_seconds"] + 180 - c["vt_ns"] / 1e9) / 0.999)))' "$WORK/clock-x.json" "$X" "$E")
    log "waiting ${w}s for every W and R item on osd.$X to be due plus 3 min"; sleep "$w"
  fi
  roff=$(rel_lines "$X" '[a-z]*' "$koff")
  note release_lines_after_restart "$roff"

  # 7. fill X
  read -r used total < <(osd_used "$X")
  nfill=$(( FILL_GIB * 1024 * 1024 * 1024 / OBJ ))
  t0=$SECONDS
  rados -p "$F" bench 36000 write -b "$OBJ" -t 16 --max-objects "$nfill" --no-cleanup \
    > "$WORK/bench-$run.txt" 2>&1 || die "fill bench failed"
  sleep 5
  read -r used2 total < <(osd_used "$X")
  note fill "{\"objects\": $nfill, \"seconds\": $((SECONDS - t0)), \"used_before\": $used, \"used_after\": $used2, \"total\": $total}"

  # 8. offline checks on X (30-40 min with a deep fsck: noout, or the MON marks X out after
  # mon_osd_down_out_interval and its PGs backfill elsewhere, leaving strays when it returns; 11-19)
  ceph osd set noout >/dev/null
  kill_osd "$X" TERM
  dev=$CEPH_BUILD/dev/osd$X
  "$CEPH_BUILD/bin/ceph-bluestore-tool.ow" --path "$dev" --command free-dump > "$WORK/free-$run.txt" 2>"$WORK/free-$run.err" \
    || die "free-dump failed on osd.$X"
  t0=$SECONDS
  if [[ $FSCK == deep ]]; then
    "$CEPH_BUILD/bin/ceph-bluestore-tool.ow" --path "$dev" --command fsck --deep 1 > "$WORK/fsck-$run.txt" 2>&1 || true
  else
    "$CEPH_BUILD/bin/ceph-bluestore-tool.ow" --path "$dev" --command fsck > "$WORK/fsck-$run.txt" 2>&1 || true
  fi
  fsck_s=$((SECONDS - t0))
  "$CEPH_BUILD/bin/ceph-bluestore-tool.ow" --path "$dev" --command qfsck > "$WORK/qfsck-$run.txt" 2>&1 || true
  python3 "$RCS/vault-scan.py" "$RC_COT" "$dev" "$X" "$WORK/mnt$X" --retired --rv-clock \
    --pools "$CID,$WID,$RID" > "$WORK/scan-s2-$run-$X.jsonl" 2> "$WORK/scan-s2-$run-$X.err" || log "scan s2 of osd.$X failed"
  chk=$(python3 "$SCEN_DIR/r06check.py" --osd "$X" --data-path "$dev" --cot "$RC_COT" --free-dump "$WORK/free-$run.txt" \
        --scan "$WORK/scan-s2-$run-$X.jsonl" --live-pools "$CID,$WID" 2>"$WORK/r06check-$run.err") || true
  [[ -n $chk ]] || chk="{\"pass\": false, \"error\": $(python3 -c 'import json,sys; print(json.dumps(open(sys.argv[1]).read()[-2000:]))' "$WORK/r06check-$run.err")}"
  restart_osd "$X"
  ceph osd unset noout >/dev/null
  wait_clean 900 || log "not clean after the offline checks"

  # 9. checks
  check=$(RC_SCAN_OSDS=$X rc_check s0-$run s2-$run)
  content=$(python3 "$SCEN_DIR/r01check.py" content "$RUN_STATE" "$C:$CID" "$WORK/scan-s2-$run-$X.jsonl" || true)
  if $RC; then
    ceph osd pool rm "$F" "$F" --yes-i-really-really-mean-it >/dev/null || log "pool rm $F failed"
  fi
  rc_keep "r06-$TS-r$run" "$WORK"/scan-s[012]-$run-$X.jsonl "$WORK"/check-s2-$run-$X.json "$WORK/fsck-$run.txt" \
    "$WORK/qfsck-$run.txt" "$WORK/policy.conf"

  rc_run_end "$(python3 - "$RC" "$WORK/fsck-$run.txt" "$WORK/qfsck-$run.txt" "$fsck_s" "$chk" "$check" "$content" \
      "$landed" "$roff" "$rebuild" "$FSCK" "$(rc_items s0-$run)" "$WORK/scan-s2-$run-$X.jsonl" "$CID" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
ft, qt = open(sys.argv[2]).read(), open(sys.argv[3]).read()
fsck_s, chk, check, content = int(sys.argv[4]), json.loads(sys.argv[5]), json.loads(sys.argv[6]), json.loads(sys.argv[7])
landed, rel_after, rebuild, mode, items0 = sys.argv[8] == "1", int(sys.argv[9]), json.loads(sys.argv[10]), sys.argv[11], int(sys.argv[12])
cid = sys.argv[14]
left = {}
for l in open(sys.argv[13]):
    x = json.loads(l); rv = x.get("rv") or {}
    p = str(x["pool"]) if x.get("kind") == "retired_object" else (rv.get("rv.pool") or rv.get("rv.ow.pool"))
    if p and not x.get("vname", "").startswith("rvctl_") and x.get("kind") != "retired_collection":
        left[p] = left.get(p, 0) + 1
r = {"rc": rc, "fsck": {"mode": mode, "pass": "fsck success" in ft, "seconds": fsck_s, "tail": ft[-400:]},
     "qfsck": {"pass": "qfsck success" in qt, "tail": qt[-400:]}, "free_list": chk,
     "expiry": check, "content_c": content, "landed_mid_release": landed,
     "release_lines_after_restart": rel_after, "rebuild": rebuild, "items_s0": items0,
     "items_left_s2_per_pool": left}
rb = rebuild["scan_mount"]["completed"] or rebuild["osd_restart"]["completed"]
base = (r["fsck"]["pass"] and r["qfsck"]["pass"] and chk.get("pass") and check["pass"]
        and content["pass"] and bool(rb) and items0 > 0)
if rc:
    # release resumed and finished: only C's items remain on X
    r["pass"] = bool(base and rel_after > 0 and set(left) <= {cid})
else:
    r["pass"] = bool(base)
print(json.dumps(r))
EOF
)"
done
rc_finish
