#!/usr/bin/env bash
# r10 — release under load (RC_CRITERIA.md, report only: "release throughput and client
# latency during release"; "r10 client p50/p99 against a run without release"). Runs
# on the ow build first, where phase B releases nothing (two runs without release).
#
# Per run:
#  1. pool I (32 PGs): an RBD image of R10_IMG_GIB GiB, filled with 4 MiB writes;
#  2. pool W (16 PGs): R10_W objects of 16 KiB, then in a new epoch 4 KiB at offset 0
#     of each (records on primary and retainer); pool R (16 PGs): R10_R objects of
#     16 KiB plus R10_RL of 4 MiB, then R is deleted (retired on every holder). W and R
#     have windows of 1 d, so nothing is due yet; scan s0 (list only);
#  3. phase A, without release: fio 4 KiB random writes, zipf:1.2, iodepth 16, for
#     R10_RUNTIME s (o02's job);
#  4. phase B: root shortens W's and R's windows to 60 s; 30 s later the same fio job
#     runs while the OSDs release. Release throughput from the OSDs' committed release
#     lines (objects and bytes over time) and BlueStore allocated before and after;
#  5. once release is done (no release line for 120 s, at most R10_DRAIN s), scan s1:
#     nothing early, everything due released within the bound.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r10-load "$@"
IMG_GIB=${R10_IMG_GIB:-4}
RUNTIME=${R10_RUNTIME:-300}
NW=${R10_W:-3000}; NR=${R10_R:-8000}; NRL=${R10_RL:-512}
DRAIN=${R10_DRAIN:-1800}
FIO=${FIO:-fio}
fio_job() {  # fio_job NAME POOL IMG OUTJSON fio-args... (ocommon.sh ow_fio_job)
  local name=$1 pool=$2 img=$3 out=$4; shift 4
  env -u LD_LIBRARY_PATH CEPH_CONF="$CEPH_CONF" "$FIO" --name="$name" --ioengine=rbd --clientname=admin \
    --pool="$pool" --rbdname="$img" --direct=1 --output-format=json --output="$out" "$@" >/dev/null 2>"$out.err" \
    || die "fio $name failed: $(tail -3 "$out.err")"
}
fio_summary() {  # (ocommon.sh ow_fio_summary)
  python3 - "$1" <<'PY'
import json, sys
j = json.load(open(sys.argv[1]))["jobs"][0]
out = {}
for k in ("read", "write"):
    s = j[k]
    if s["total_ios"] == 0:
        continue
    p = s["clat_ns"].get("percentile", {})
    out[k] = {"ios": s["total_ios"], "iops": round(s["iops"], 1), "bw_MiBps": round(s["bw_bytes"] / 2**20, 2),
              "clat_p50_ms": round(p.get("50.000000", 0) / 1e6, 3), "clat_p99_ms": round(p.get("99.000000", 0) / 1e6, 3),
              "runtime_s": round(j["job_runtime"] / 1000, 1)}
print(json.dumps(out))
PY
}
alloc_all() {
  local n res="{"
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" perf dump bluestore -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["bluestore"]["allocated"])'),"
  done
  echo "${res%,}}"
}
log_offsets() {
  local n res="{"
  for n in $(osd_ids); do res+="\"$n\": $(stat -c %s "$CEPH_BUILD/out/osd.$n.log"),"; done
  echo "${res%,}}"
}
# release lines since OFFSETS (JSON) -> per-OSD and total objects, bytes, first and last time
release_stats() {
  python3 - "$CEPH_BUILD/out" "$1" <<'PY'
import json, re, sys, datetime
d, offs = sys.argv[1], json.loads(sys.argv[2])
rx = re.compile(r"^(\S+) .*released path=release_(\w+) .*bytes=(\d+) objects=(\d+) r=0")
tot = {"objects": 0, "bytes": 0, "lines": 0, "first": None, "last": None, "per_osd": {}, "per_kind": {}}
def ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
for n, off in offs.items():
    f = open("%s/osd.%s.log" % (d, n), "rb"); f.seek(off)
    o = {"objects": 0, "bytes": 0, "first": None, "last": None}
    for raw in f:
        m = rx.search(raw.decode(errors="replace"))
        if not m:
            continue
        try:
            t = ts(m.group(1))
        except ValueError:
            continue
        ob, by = int(m.group(4)), int(m.group(3))
        o["objects"] += ob; o["bytes"] += by
        o["first"] = t if o["first"] is None else o["first"]; o["last"] = t
        k = tot["per_kind"].setdefault(m.group(2), [0, 0]); k[0] += ob; k[1] += by
        tot["lines"] += 1
    if o["first"] is not None:
        o["seconds"] = round(o["last"] - o["first"], 1)
        o["objects_per_s"] = round(o["objects"] / max(1, o["last"] - o["first"]), 1)
        o["MiB_per_s"] = round(o["bytes"] / 2**20 / max(1, o["last"] - o["first"]), 2)
        tot["first"] = o["first"] if tot["first"] is None else min(tot["first"], o["first"])
        tot["last"] = o["last"] if tot["last"] is None else max(tot["last"], o["last"])
    tot["objects"] += o["objects"]; tot["bytes"] += o["bytes"]
    tot["per_osd"][n] = o
if tot["first"] is not None:
    tot["seconds"] = round(tot["last"] - tot["first"], 1)
print(json.dumps(tot))
PY
}

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"img_gib\": $IMG_GIB, \"runtime_s\": $RUNTIME, \"w\": $NW, \"r\": $NR, \"rl\": $NRL}"
  I=r10i-$TS-$run; W=r10w-$TS-$run; R=r10r-$TS-$run
  IID=$(rc_new_pool "$I" 32); WID=$(rc_new_pool "$W" 16); RID=$(rc_new_pool "$R" 16)
  note pools "{\"i\": $IID, \"w\": $WID, \"r\": $RID}"
  pol() {
    printf '[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\n[pool %s]\nwindows = %s\n[pool %s]\nwindows = %s\n' \
      "$WID" "$2" "$RID" "$2" > "$1"
  }
  pol "$WORK/held.conf" "1d 1d 0"; pol "$WORK/short.conf" "60s 60s 0"
  rc_policy_set "$WORK/held.conf"

  # 1. image
  "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" create --size "${IMG_GIB}G" --image-feature layering "$I/img" 2>/dev/null || die "rbd create"
  fio_job fill "$I" img "$WORK/fill.json" --rw=write --bs=4M --iodepth=8
  note fill "$(fio_summary "$WORK/fill.json")"
  # 2. the release set
  wr=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" write --pool "$W" --prefix w --count "$NW" --size 16384) || die "write W"
  rr=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" write --pool "$R" --prefix r --count "$NR" --size 16384) || die "write R"
  rl=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" write --pool "$R" --prefix l --count "$NRL" --size 4194304) || die "write R large"
  E=$(rc_wait_new_epoch)
  ow=$(CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r06ops.py" overwrite --pool "$W" --prefix w --count "$NW" --len 4096) || die "overwrite W"
  note writes "{\"w\": $wr, \"r\": $rr, \"r_large\": $rl, \"overwrite\": $ow, \"epochs\": $E}"
  ceph osd pool rm "$R" "$R" --yes-i-really-really-mean-it >/dev/null || die "pool rm $R"
  sleep 30
  rc_scan s0-$run "$WID,$RID"
  # records are held through epoch + 1: wait for epoch + 2 everywhere before phase B
  if $RC; then
    while :; do
      rc_clocks "$WORK/clock.json"
      python3 -c 'import json,sys
c = json.load(open(sys.argv[1])); e = json.loads(sys.argv[2])
sys.exit(0 if all(v["epoch"] >= e[n] + 2 for n, v in c.items()) else 1)' "$WORK/clock.json" "$E" && break
      sleep 20
    done
  fi

  # 3. phase A
  fio_job zipf-a "$I" img "$WORK/zipf-a.json" --rw=randwrite --bs=4k --iodepth=16 \
    --random_distribution=zipf:1.2 --time_based --runtime="$RUNTIME"
  fa=$(fio_summary "$WORK/zipf-a.json")
  # 4. phase B
  a0=$(alloc_all); offs=$(log_offsets)
  rc_policy_set "$WORK/short.conf"
  sleep 30
  rc_vt_now "$WORK/vt-short-$run.json"
  tb0=$(date +%s)
  fio_job zipf-b "$I" img "$WORK/zipf-b.json" --rw=randwrite --bs=4k --iodepth=16 \
    --random_distribution=zipf:1.2 --time_based --runtime="$RUNTIME"
  tb1=$(date +%s)
  fb=$(fio_summary "$WORK/zipf-b.json")
  # 5. drain
  t0=$SECONDS; quiet=0; last=-1
  while (( SECONDS - t0 < DRAIN )); do
    n=$(release_stats "$offs" | python3 -c 'import json,sys; print(json.load(sys.stdin)["lines"])')
    if [[ $n == "$last" ]]; then quiet=$((quiet + 20)); else quiet=0; last=$n; fi
    (( quiet >= 120 )) && break
    sleep 20
  done
  rs=$(release_stats "$offs")
  a1=$(alloc_all)
  rc_scan s1-$run "$WID,$RID"
  check1=$(RC_FLOOR=$WORK/vt-short-$run.json rc_check s0-$run s1-$run "$WORK/short.conf")
  rc_keep "r10-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/check-*-$run-*.json "$WORK"/zipf-*.json "$WORK"/*.conf

  rc_run_end "$(python3 - "$RC" "$fa" "$fb" "$rs" "$a0" "$a1" "$check1" "$tb0" "$tb1" "$(rc_items s0-$run)" "$(rc_items s1-$run)" <<'EOF'
import json, sys
rc = sys.argv[1] == "true"
fa, fb, rs, a0, a1, c1 = (json.loads(x) for x in sys.argv[2:8])
tb0, tb1, i0, i1 = int(sys.argv[8]), int(sys.argv[9]), int(sys.argv[10]), int(sys.argv[11])
overlap = None
if rs.get("first") is not None:
    overlap = round(max(0, min(tb1, rs["last"]) - max(tb0, rs["first"])) / max(1, tb1 - tb0), 3)
freed = sum(a0[n] - a1[n] for n in a0)
r = {"rc": rc, "fio_without_release": fa, "fio_during_release": fb, "release": rs,
     "release_overlap_with_fio": overlap, "allocated_freed_bytes": freed,
     "items_s0": i0, "items_s1": i1, "check_s1": c1}
if fa.get("write") and fb.get("write"):
    r["p50_ratio"] = round(fb["write"]["clat_p50_ms"] / max(1e-9, fa["write"]["clat_p50_ms"]), 3)
    r["p99_ratio"] = round(fb["write"]["clat_p99_ms"] / max(1e-9, fa["write"]["clat_p99_ms"]), 3)
if rc:
    r["pass"] = bool(c1["pass"] and i0 > 0 and i1 == 0 and rs["objects"] > 0 and fa and fb)
else:
    r["pass"] = bool(c1["pass"] and i0 > 0 and i1 == i0 and rs["objects"] == 0 and fa and fb)
print(json.dumps(r))
EOF
)"
done
rc_finish
