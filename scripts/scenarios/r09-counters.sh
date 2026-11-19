#!/usr/bin/env bash
# r09 — deletion counters against the client op log (RC_CRITERIA.md, report only:
# "deletion counters against the client op log"). Runs on the ow build first (no
# counters there; the baseline checks the script and the op log).
#
# Per run, pools M (8 PGs) and K (4 PGs):
#  1. M: 60 objects of mixed sizes; K: 30 objects of 128 KiB;
#  2. stray: one PG of M upmapped off its third OSD and back (two stray copies);
#  3. in a new epoch: 64 KiB at offset 0 of m0..m19, then again of m0..m9 (the same
#     records: no new record, no new bytes); delete m20..m39; delete m40 with its
#     retainer down (recovery delete on the retainer);
#  4. delete pool K (retired on every holder);
#  5. 90 s later (counters flush every 60 s): `rv counters dump <pool>` on every OSD,
#     summed, against what the op log implies on the retaining OSDs:
#       delete    2 per delete (primary, retainer); also 2 for m40 (its primary and the
#                 replica that is rank 1 while the retainer is down), bytes x size
#       recovery  1 (m40 on its retainer)
#       overwrite 2 records per object overwritten in the epoch, min(size, 64 KiB) each
#       retire    3 holders x K's objects and bytes
#       stray     the moved PG's objects, once per move (two moves)
#     overwrite objects also count every record when it is created (build.md, step 6),
#     so each put adds 2 objects of 0 bytes, and data movement (backfill pushes) adds a
#     few more; overwrite passes when its bytes match and its objects are at least that.
# The retainer of m40 is stopped with SIGTERM: its umount flushes its counters. A
# SIGKILL loses up to 60 s of them (design section 8), which the first rc run showed
# (osd.4 counted no deletes); that loss is by design and is not what r09 measures.
# The comparison is reported; "pass" is that every other object count matches (bytes
# are reported with their ratio).
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r09-counters "$@"
SIZES=(4096 65536 131072 262144 1048576 3000000)
ceph osd set-require-min-compat-client luminous --yes-i-really-mean-it >/dev/null 2>&1 || true

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{}"
  M=r09m-$TS-$run; K=r09k-$TS-$run
  MID=$(rc_new_pool "$M" 8); KID=$(rc_new_pool "$K" 4)
  note pools "{\"m\": $MID, \"k\": $KID}"
  : > "$WORK/oplog-$run.jsonl"
  opl() { echo "{\"op\": \"$1\", \"pool\": $2, \"name\": \"$3\", \"bytes\": $4}" >> "$WORK/oplog-$run.jsonl"; }
  for i in $(seq 0 59); do s=${SIZES[$(( i % ${#SIZES[@]} ))]}; put_obj "m$i" "$s" "" "" "$M"; opl put "$MID" "m$i" "$s"; done
  for i in $(seq 0 29); do put_obj "k$i" 131072 "" "" "$K"; opl put "$KID" "k$i" 131072; done
  wait_clean 600 || die "not clean"

  # 2. stray
  spg=$(ceph pg ls-by-pool "$M" -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
p = max(d, key=lambda p: p["stat_sum"]["num_objects"]); print(p["pgid"], p["stat_sum"]["num_objects"], p["stat_sum"]["num_bytes"], *p["acting"])')
  read -r SPG SN SB A0 A1 A2 <<<"$spg"
  Y=$(python3 -c 'import sys; a = set(sys.argv[1:4]); print([n for n in sys.argv[4:] if n not in a][0])' "$A0" "$A1" "$A2" $(osd_ids))
  ceph osd pg-upmap-items "$SPG" "$A2" "$Y" >/dev/null || die "upmap $SPG"
  sleep 5; wait_clean 900 || die "not clean after upmap"
  ceph osd rm-pg-upmap-items "$SPG" >/dev/null || die "rm upmap $SPG"
  sleep 5; wait_clean 900 || die "not clean after upmap removal"
  sleep 20
  opl stray_move "$MID" "$SPG" "$SB"; opl stray_move "$MID" "$SPG" "$SB"
  note stray "{\"pg\": \"$SPG\", \"objects\": $SN, \"bytes\": $SB, \"from\": $A2, \"to\": $Y}"

  # 3. the epoch's ops
  E=$(rc_wait_new_epoch)
  note epochs "$E"
  head -c 65536 /dev/urandom > "$WORK/ow64k"
  for i in $(seq 0 19); do rados -p "$M" put "m$i" "$WORK/ow64k" --offset 0 || die "overwrite m$i"; s=${SIZES[$(( i % ${#SIZES[@]} ))]}; opl overwrite "$MID" "m$i" $(( s < 65536 ? s : 65536 )); done
  for i in $(seq 0 9); do rados -p "$M" put "m$i" "$WORK/ow64k" --offset 0 || die "overwrite m$i"; opl overwrite_again "$MID" "m$i" 65536; done
  for i in $(seq 20 39); do
    del_obj "m$i" "" "" "$M" || die "delete m$i"; opl delete "$MID" "m$i" "${SIZES[$(( i % ${#SIZES[@]} ))]}"
  done
  read -r -a racting <<<"$(acting_set "$M" m40)"
  R=${racting[1]}
  ceph osd set noout >/dev/null
  kill_osd "$R" TERM
  wait_pg_active "$(pg_of "$M" m40)" || die "m40's PG not active"
  del_obj m40 "" "" "$M" || die "delete m40"; opl delete_retainer_down "$MID" m40 "${SIZES[$(( 40 % ${#SIZES[@]} ))]}"
  restart_osd "$R"
  ceph osd unset noout >/dev/null
  wait_clean 900 || die "not clean after the recovery delete"
  left=$(rc_epoch_seconds_left "$E"); note epoch_left_after_ops "$left"

  # 4. retire K
  ceph osd pool rm "$K" "$K" --yes-i-really-really-mean-it >/dev/null || die "pool rm $K"
  opl pool_rm "$KID" "" "$(( 30 * 131072 ))"
  sleep 90

  # 5. counters
  rc_counters "$WORK/counters-$run.json"
  rc_keep "r09-$TS-r$run" "$WORK/oplog-$run.jsonl" "$WORK/counters-$run.json"
  rc_run_end "$(python3 - "$RC" "$WORK/oplog-$run.jsonl" "$WORK/counters-$run.json" "$MID" "$KID" "$SN" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
ops = [json.loads(l) for l in open(sys.argv[2])]
cnt = json.load(open(sys.argv[3]))
mid, kid, sn = int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6])
KINDS = ("delete", "overwrite", "retire", "stray", "recovery")
want = {p: {k: [0, 0] for k in KINDS} for p in (mid, kid)}
def add(p, k, o, b):
    want[p][k][0] += o; want[p][k][1] += b
for x in ops:
    if x["op"] == "put":
        add(x["pool"], "overwrite", 2, 0)
    elif x["op"] == "delete":
        add(x["pool"], "delete", 2, 2 * x["bytes"])
    elif x["op"] == "delete_retainer_down":
        # with the retainer down the acting set shrinks, and its next member is rank 1,
        # so it retains as retainer (11-18: acting [2,4], osd.4 path=repop)
        add(x["pool"], "delete", 2, 2 * x["bytes"]); add(x["pool"], "recovery", 1, x["bytes"])
    elif x["op"] == "overwrite":
        add(x["pool"], "overwrite", 2, 2 * x["bytes"])
    elif x["op"] == "stray_move":
        add(x["pool"], "stray", sn, x["bytes"])
    elif x["op"] == "pool_rm":
        add(x["pool"], "retire", 3 * 30, 3 * x["bytes"])
got = {p: {k: [0, 0] for k in KINDS} for p in (mid, kid)}
dumps = 0
for osd, v in cnt.items():
    d = v.get("dump") or {}
    d = d.get("rv_counters", d)
    for row in d.get("pools", []):
        dumps += 1
        p = row["pool"]
        if p in got:
            for k in KINDS:
                got[p][k][0] += row[k]["objects"]; got[p][k][1] += row[k]["bytes"]
cmp = {}
ok = True
for p in (mid, kid):
    for k in KINDS:
        w, g = want[p][k], got[p][k]
        if w == [0, 0] and g == [0, 0]:
            continue
        cmp["%d:%s" % (p, k)] = {"want_objects": w[0], "got_objects": g[0], "want_bytes": w[1],
                                 "got_bytes": g[1], "bytes_ratio": round(g[1] / w[1], 4) if w[1] else None}
        if k == "overwrite":
            cmp["%d:%s" % (p, k)]["extra_objects"] = g[0] - w[0]
            ok = ok and g[0] >= w[0] and g[1] == w[1]
        else:
            ok = ok and w[0] == g[0]
r = {"rc": rc, "compare": cmp, "counter_rows": dumps, "ops": len(ops)}
r["pass"] = ok if rc else (dumps == 0 and len(ops) > 0)
print(json.dumps(r))
EOF
)"
done
rc_finish
