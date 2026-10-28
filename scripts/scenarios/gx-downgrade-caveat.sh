#!/usr/bin/env bash
# gx — the downgrade caveat (PGD_CRITERIA.md, report only): a vanilla OSD booting on
# retired collections deletes them. Needs the pgd build installed.
#
#  1. pool of GX_COUNT objects, deleted on pgd: every holder retires its PGs;
#  2. X = the OSD holding the most of them; stop X, scan its disk (retired count);
#  3. start X from bin/ceph-osd.vanilla (only X; the others stay on pgd); wait until
#     its PG count settles; stop X, scan again;
#  4. start X from the pgd binary again.
# Expected (design.md, downgrade caveat): after 3, X has none of the pool's
# retired collections left; vanilla instantiated each as a zombie PG from the
# tombstone and deleted it.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RUNS=1
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init gx-downgrade-caveat "$@"
[[ $MODE == pgd ]] || die "needs the pgd build"
COUNT=${GX_COUNT:-300}
COT=$CEPH_BUILD/bin/ceph-objectstore-tool
run_begin 1 "{\"objects\": $COUNT}"
P=gx-$TS
g_create_pool "$P" 16
PID=$(pool_id_of "$P")
python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$COUNT" --seed 900 --small-only --out "$WORK/client.jsonl"
wait_clean 600
g_snapshot_holders "$P" "$WORK/holders.json"
PGIDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))))' "$WORK/holders.json")
note delete "$(g_delete_pool "$P" "$WORK/holders.json")"
X=$(python3 -c 'import collections,json,sys
h = json.load(open(sys.argv[1])); print(collections.Counter(o for a in h.values() for o in a).most_common(1)[0][0])' "$WORK/holders.json")
xpgs=$(python3 -c 'import json,sys; print(sum(int(sys.argv[2]) in a for a in json.load(open(sys.argv[1])).values()))' "$WORK/holders.json" "$X")

scan_x() {  # scan_x OUT -> "retired unretired"
  python3 "$SCEN_DIR/../vault-scan.py" "$COT" "$CEPH_BUILD/dev/osd$X" "$X" "$WORK/mnt" --retired-only --sample 0 \
    --pgids "$PGIDS" > "$1"
  echo "$(grep -c '"retired_collection"' "$1") $(grep -c '"pg_collection"' "$1")"
}
ceph osd set noout >/dev/null
kill_osd "$X" TERM
read -r r0 u0 < <(scan_x "$WORK/scan-before.jsonl")
off=$(stat -c %s "$CEPH_BUILD/out/osd.$X.log")
(cd "$CEPH_BUILD" && bin/ceph-osd.vanilla -i "$X" -c "$CEPH_CONF" >/dev/null 2>&1) || die "vanilla osd.$X failed to start"
for k in $(seq 1 180); do [[ $(_osd_up "$X") == 1 ]] && break; sleep 1; done
sleep 30   # let it work through the zombie PGs
vlog=$(tail -c +"$((off + 1))" "$CEPH_BUILD/out/osd.$X.log" | grep -cE "pg\[$PID\.[0-9a-f]+\(" || true)
kill_osd "$X" TERM
read -r r1 u1 < <(scan_x "$WORK/scan-after.jsonl")
restart_osd "$X"
ceph osd unset noout >/dev/null
rv_check_osd_binaries || log "warning: an OSD runs a stale binary"
res=$(python3 -c 'import json,sys
x, n, r0, u0, r1, u1, vl = map(int, sys.argv[1:8])
print(json.dumps({"osd": x, "x_pgs": n, "before": {"retired": r0, "unretired": u0},
                  "after_vanilla_boot": {"retired": r1, "unretired": u1}, "vanilla_log_lines_for_pool": vl,
                  "caveat_shown": r0 == n and r1 == 0 and u1 == 0}))' "$X" "$xpgs" "$r0" "$u0" "$r1" "$u1" "$vlog")
log "downgrade caveat: $res"
RV_FSCK=off run_end "{\"gx\": $res}"
RV_DEEP_FSCK_BATCH=0 scenario_finish
