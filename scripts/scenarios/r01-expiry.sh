#!/usr/bin/env bash
# r01 — expiry of every kind (RC_CRITERIA.md: no early release, release, restore after
# partial release). Runs on the ow build first (nothing may be released there), then rc.
#
# Per run, two new pools P (8 PGs) and D (4 PGs), size 3. The policy file gives them
# windows T1 T2 0 (default 40m 5m); [default] stays long, so nothing else on the
# cluster (the existing vault) becomes due.
#   1. write 40 objects of 256 KiB to P and 12 to D;
#   2. stray: upmap one PG of P off its third OSD and back again (two stray copies,
#      rv.stray_lost=0: T2);
#   3. epoch-start manifest of P, then wait until every OSD is in a new record epoch;
#   4. in that epoch: overwrite 64 KiB of objects 0-9 (records), delete objects 10-19
#      (primary T1, retainer T2), and delete object 20 while its retainer is down
#      (recovery delete on the retainer: T1);
#   5. delete pool D (retired collections on every holder: T1);
#   6. scan s0 of every OSD, with data: every entry and retired object matches the
#      client's checksums;
#   7. once the T2 items are due and no T1 item is (s1, about 11 min of vault time
#      after the epoch start): scan with data plus a restore from each primary, and
#      check no early release against s0;
#   8. once every item is due plus the release bound (s2, about 56 min): every item
#      released, nothing early, space returned, quick fsck clean.
# The checks read the disk (vault-scan.py, rcexpiry.py, owrestore.py), never the log.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
# r02 (asymmetric windows) is this scenario with R01_NAME=r02-asymmetric and
# R01_STRICT_ROLES=1: at s1, between T2 and T1, every T2 item due 60 s before the scan
# is gone (late_strict empty) and every T1 item is still there (no early release),
# and the restores come from the primaries alone
R01_NAME=${R01_NAME:-r01-expiry}
rc_init "$R01_NAME" "$@"

T1=${R01_T1:-2400}   # seconds; a scan of 6 OSDs takes about 10 min, and s1 must end before any T1 item is due
T2=${R01_T2:-300}
S1_AT=${R01_S1_AT:-660}           # vault seconds after the epoch start
S2_AT=${R01_S2_AT:-$(( T1 + EPOCH_S + RC_BOUND + 120 ))}
ceph osd set-require-min-compat-client luminous --yes-i-really-mean-it >/dev/null 2>&1 || true

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"t1\": $T1, \"t2\": $T2, \"s1_at\": $S1_AT, \"s2_at\": $S2_AT}"
  P=r01p-$TS-$run; D=r01d-$TS-$run
  for pool in "$P:8" "$D:4"; do
    ceph osd pool create "${pool%%:*}" "${pool##*:}" "${pool##*:}" replicated >/dev/null || die "create $pool"
    ceph osd pool set "${pool%%:*}" pg_autoscale_mode off >/dev/null
    ceph osd pool application enable "${pool%%:*}" rados >/dev/null
  done
  wait_clean 600 || die "pools not clean"
  PID=$(pool_id_of "$P"); DID=$(pool_id_of "$D")
  note pools "{\"p\": $PID, \"d\": $DID}"
  cat > "$WORK/policy.conf" <<EOF
[global]
version = 1
[default]
windows = 3650d 3650d 0
[pool $PID]
windows = ${T1}s ${T2}s 0
[pool $DID]
windows = ${T1}s ${T2}s 0
EOF
  rc_policy_set "$WORK/policy.conf"
  for i in $(seq 0 39); do put_obj "obj$i" 262144 "" "" "$P"; done
  for i in $(seq 0 11); do put_obj "dobj$i" 131072 "" "" "$D"; done

  # stray: one PG of P moved off its third OSD (Y takes it), then back
  spg=$(ceph pg ls-by-pool "$P" -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
p = max(d, key=lambda p: p["stat_sum"]["num_objects"]); print(p["pgid"], *p["acting"])')
  read -r SPG A0 A1 A2 <<<"$spg"
  Y=$(python3 -c 'import sys; a = set(sys.argv[1:4]); print([n for n in sys.argv[4:] if n not in a][0])' \
      "$A0" "$A1" "$A2" $(osd_ids))
  note stray "{\"pg\": \"$SPG\", \"from\": $A2, \"to\": $Y}"
  ceph osd pg-upmap-items "$SPG" "$A2" "$Y" >/dev/null || die "upmap $SPG"
  sleep 5; wait_clean 900 || die "not clean after upmap"
  ceph osd rm-pg-upmap-items "$SPG" >/dev/null || die "rm upmap $SPG"
  sleep 5; wait_clean 900 || die "not clean after upmap removal"

  ceph pg ls-by-pool "$P" -f json | python3 "$RCS/owrun.py" holders > "$WORK/holders-$run.json"
  python3 "$RCS/owmanifest.py" take "$OWSPARSE" "$CEPH_CONF" "$P" "$WORK/m0-$run.jsonl" >/dev/null \
    || die "manifest of $P"
  E=$(rc_wait_new_epoch)
  note epochs "$E"
  EPOCH_T0=$SECONDS

  for i in $(seq 0 9); do
    head -c 65536 /dev/urandom > "$WORK/ow.$i"
    rados -p "$P" put "obj$i" "$WORK/ow.$i" --offset 65536 || die "overwrite obj$i"
  done
  for i in $(seq 10 19); do del_obj "obj$i" "" "" "$P" || die "delete obj$i"; done
  # recovery delete: obj20's retainer misses the delete and applies it in recovery
  rpg=$(pg_of "$P" obj20)
  read -r -a racting <<<"$(acting_set "$P" obj20)"
  R=${racting[1]}
  note recovery "{\"pg\": \"$rpg\", \"retainer\": $R}"
  ceph osd set noout >/dev/null
  kill_osd "$R" KILL
  wait_pg_active "$rpg" || die "PG $rpg not active without osd.$R"
  del_obj obj20 "" "" "$P" || die "delete obj20"
  restart_osd "$R"
  ceph osd unset noout >/dev/null
  wait_clean 900 || die "not clean after the recovery delete"
  left=$(rc_epoch_seconds_left "$E")
  note epoch_left_after_workload "$left"
  (( left > 0 )) || log "WARNING: an OSD left the workload epoch (left=$left); records span two epochs"

  dexp=$(ceph pg ls-by-pool "$D" -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
print(sum(len(p["acting"]) for p in d))')
  ceph osd pool rm "$D" "$D" --yes-i-really-really-mean-it >/dev/null || die "pool rm $D"
  note retired_expected "$dexp"
  sleep 30

  # names the restore checks: what the epoch's workload touched
  printf 'obj%s\n' $(seq 0 20) > "$WORK/names-$run.txt"
  e0=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["0"])' "$E")
  python3 "$RCS/owrun.py" expect "$PID" 8 "$WORK/holders-$run.json" "$e0" "$WORK/m0-$run.jsonl" \
    "$WORK/names-$run.txt" "$WORK/exp-$run" >/dev/null || die "expect"
  # rc: each OSD's own epoch start; s1 restores from the primaries only (the
  # retainers' T2 items are due by then); ow keeps every line
  mkdir -p "$WORK/exp1-$run"
  python3 - "$WORK/exp-$run" "$WORK/exp1-$run" "$E" "$RC" <<'EOF'
import json, os, sys
src, dst, E, rc = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4] == "true"
for f in os.listdir(src):
    osd = f[len("expect-"):-len(".jsonl")]
    with open(os.path.join(dst, f), "w") as o:
        for l in open(os.path.join(src, f)):
            x = json.loads(l)
            if rc:
                if x["role"] != "primary":
                    continue
                x["start"] = E["_start"][osd] if "_start" in E else E[osd] * E["_es"]
            o.write(json.dumps(x) + "\n")
EOF

  RC_RESTORE_POOL=$PID
  rc_statfs "$WORK/statfs-s0-$run.json"
  rc_scan s0-$run "$PID,$DID" --data
  python3 "$SCEN_DIR/r01check.py" kinds "$PID" "$DID" "$WORK"/scan-s0-$run-*.jsonl > "$WORK/kinds-s0-$run.json"
  content0=$(python3 "$SCEN_DIR/r01check.py" content "$RUN_STATE" "$P:$PID,$D:$DID" "$WORK"/scan-s0-$run-*.jsonl || true)
  log "s0 kinds: $(cat "$WORK/kinds-s0-$run.json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["total"])')"

  # s1: T2 items due, T1 items not (vault time on the OSDs; the scan stops each one,
  # which stops its clock, so wait on real time from the epoch start as an upper bound)
  w=$(( S1_AT - (SECONDS - EPOCH_T0) )); (( w > 0 )) && { log "waiting ${w}s for s1"; sleep "$w"; }
  RC_EXPDIR=$WORK/exp1-$run rc_scan s1-$run "$PID,$DID" --data
  check1=$(rc_check s0-$run s1-$run)
  python3 "$SCEN_DIR/r01check.py" kinds "$PID" "$DID" "$WORK"/scan-s1-$run-*.jsonl > "$WORK/kinds-s1-$run.json"
  content1=$(python3 "$SCEN_DIR/r01check.py" content "$RUN_STATE" "$P:$PID,$D:$DID" "$WORK"/scan-s1-$run-*.jsonl || true)
  restore1=$(python3 "$SCEN_DIR/r01check.py" restore "$WORK"/restore-s1-$run-*.jsonl || true)

  w=$(( S2_AT - (SECONDS - EPOCH_T0) )); (( w > 0 )) && { log "waiting ${w}s for s2"; sleep "$w"; }
  rc_statfs "$WORK/statfs-s2pre-$run.json"
  RC_FSCK=quick rc_scan s2-$run "$PID,$DID"
  check2=$(rc_check s0-$run s2-$run)
  python3 "$SCEN_DIR/r01check.py" kinds "$PID" "$DID" "$WORK"/scan-s2-$run-*.jsonl > "$WORK/kinds-s2-$run.json"
  rc_statfs "$WORK/statfs-s2-$run.json"
  rc_counters "$WORK/counters-$run.json"
  fsck2=$(for n in $(osd_ids); do cat "$WORK/fsck-s2-$run-$n.txt"; done | python3 -c 'import json,sys
t = sys.stdin.read(); print(json.dumps({"pass": t.count("fsck success") == int(sys.argv[1]), "output": t[-600:]}))' "$(osd_ids | wc -w)")
  # s2: everything gone on rc; on ow, everything still there
  remain=$(python3 -c 'import json,sys; print(sum(json.load(open(sys.argv[1]))["total"].values()))' "$WORK/kinds-s2-$run.json")

  for f in scan-s0-$run scan-s1-$run scan-s2-$run restore-s1-$run check-s1-$run check-s2-$run; do
    mkdir -p "$RESULTS/logs/$R01_NAME-$TS-r$run"
    cp "$WORK"/$f-*.json* "$RESULTS/logs/$R01_NAME-$TS-r$run/" 2>/dev/null || true
  done
  cp "$WORK"/{kinds,statfs,counters}-*"$run".json "$WORK/policy.conf" "$RESULTS/logs/$R01_NAME-$TS-r$run/" 2>/dev/null || true

  rc_run_end "$(python3 - "$RC" "$check1" "$check2" "$content0" "$content1" "$restore1" "$fsck2" "$remain" \
      "$WORK/kinds-s0-$run.json" <<'EOF'
import json, os, sys
rc = sys.argv[1] == "true"
c1, c2, k0 = json.loads(sys.argv[2]), json.loads(sys.argv[3]), json.load(open(sys.argv[9]))
con0, con1, res1, fsck = (json.loads(x) if x else {"pass": False, "error": "no output"}
                          for x in sys.argv[4:8])
remain = int(sys.argv[8])
kinds = k0["total"]
# every kind was created: deletes (primary and retainer), recovery, stray, records, retired
need = {"delete:primary": 1, "delete:retainer": 1, "recovery:recovery": 1, "record:": 1,
        "retired_collection": 1, "retired_object": 1}
if rc:   # ow records carry no role
    need.update({"record:primary": 1, "record:retainer": 1})
made = {k: sum(v for kk, v in kinds.items() if kk.startswith(k)) for k in need}
made["stray"] = sum(v for kk, v in kinds.items() if kk.startswith("stray:"))
all_kinds = all(made[k] >= 1 for k in need) and made["stray"] >= 1
r = {"rc": rc, "all_kinds_created": {"pass": all_kinds, "made": made},
     "no_early_release_s1": c1, "no_early_release_s2": c2,
     "content_s0": con0, "content_s1": con1, "restore_s1": res1, "quick_fsck_s2": fsck,
     "items_remaining_s2": remain}
strict = os.environ.get("R01_STRICT_ROLES") == "1"
if rc and strict:
    ls = {}
    for v in c1["per_osd"].values():
        for k, n in (v.get("late_strict") or {}).items():
            ls[k] = ls.get(k, 0) + n
    t1_present = sum(n for v in c1["per_osd"].values()
                     for k, n in (v.get("present_by_kind_role") or {}).items()
                     if k.startswith(("delete:primary", "record:primary", "recovery", "retired")))
    r["roles_s1"] = {"pass": not ls and t1_present > 0, "t2_due_still_present": ls,
                     "t1_items_present": t1_present}
if rc:
    r["pass"] = (all_kinds and c1["pass"] and c2["pass"] and con0["pass"] and con1["pass"]
                 and res1["pass"] and fsck["pass"] and remain == 0
                 and r.get("roles_s1", {"pass": True})["pass"])
else:
    # ow baseline: nothing released at all; s2's late check does not apply
    r["pass"] = (all_kinds and c1["pass"] and c2["pass"] and con0["pass"] and con1["pass"]
                 and res1["pass"] and fsck["pass"] and remain == sum(kinds.values()))
print(json.dumps(r))
EOF
)"
done
rc_finish
