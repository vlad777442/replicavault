#!/usr/bin/env bash
# o05 follow-up (report only, 2026-11-11): o05-o02 under compression_mode=force showed
# no copy-path bytes, while o05-o04 under the same setting copied 99.3 %. Was the RBD
# fill stored compressed at all?
#
# A 1 GiB image with bluestore_compression_mode=force, filled by fio exactly as
# o02-db-zipf.sh does for --setting compress (4 MiB writes, buffer_compress_percentage=50,
# refill_buffers); BlueStore's compression counters (compress_success_count,
# compress_rejected_count, compressed_allocated, compressed_original) on every
# OSD before and after the fill, with no OSD restart in between; then one epoch of
# o02's 4 KiB zipf writes and the rv_* counter deltas (release vs copy). Then the
# same with librados-written data (o04ops.py --compressible) for comparison.
# OSD counters, not a disk scan: this explains a path share, it is not gate evidence.
#
#   o05-compress-check.sh            -> results/ow/o05-compress-check-<ts>.json
set -euo pipefail
source "$(dirname "$0")/ocommon.sh"
ow_init o05-compress-check --runs 1
ctr() {  # ctr OUT: per-OSD bluestore compression and rv_* counters
  local n res="{"
  for n in $(osd_ids); do
    res+="\"$n\": $(ceph tell "osd.$n" perf dump bluestore -f json | python3 -c '
import json,sys
b = json.load(sys.stdin).get("bluestore", {})
print(json.dumps({k: b[k] for k in b if k.startswith("rv_") or "compress" in k}))'),"
  done
  echo "${res%,}}" > "$1"
}
delta() {  # delta A B -> summed deltas of every counter
  python3 - "$1" "$2" <<'PY'
import json, sys
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
out = {}
for o in b:
    for k, v in b[o].items():
        if isinstance(v, (int, float)):
            out[k] = out.get(k, 0) + v - a[o].get(k, 0)
print(json.dumps(out))
PY
}
ow_run_begin 1 '{"image_gib": 1}'
ow_setting_apply compress
POOL=o05cc-$TS
ow_pool "$POOL" 16 rbd
ow_rbd_image "$POOL" img 1G >/dev/null
ctr "$RUN_DIR/c0.json"
ow_fio_job fill "$POOL" img "$RUN_DIR/fill.json" --rw=write --bs=4M --iodepth=8 \
  --buffer_compress_percentage=50 --refill_buffers
sleep 5
ctr "$RUN_DIR/c1.json"
E=$(ow_wait_boundary)
ow_fio_job zipf "$POOL" img "$RUN_DIR/zipf.json" --rw=randwrite --bs=4k \
  --random_distribution=zipf:1.2 --iodepth=16 --time_based --runtime=60 --randseed=7 \
  --buffer_compress_percentage=50 --refill_buffers
ctr "$RUN_DIR/c2.json"
# the same with librados-written compressible data (o04's generator)
P2=o05cc-rados-$TS
ow_pool "$P2" 16
python3 "$SCEN_DIR/o04ops.py" prepare "$CEPH_CONF" "$P2" 100 1 --compressible >/dev/null
sleep 5
ctr "$RUN_DIR/c3.json"
fill_d=$(delta "$RUN_DIR/c0.json" "$RUN_DIR/c1.json")
zipf_d=$(delta "$RUN_DIR/c1.json" "$RUN_DIR/c2.json")
rados_d=$(delta "$RUN_DIR/c2.json" "$RUN_DIR/c3.json")
ow_setting_clear compress
python3 - "$OUT" "$TS" "$MODE" "$CEPH_GIT" "$E" "$fill_d" "$zipf_d" "$rados_d" <<'PY'
import json, sys
out, ts, mode, git, E, f, z, r = sys.argv[1:9]
res = {"scenario": "o05-compress-check", "timestamp": ts, "mode": mode, "ceph_git": git,
       "epoch": int(E), "rbd_fill_counters": json.loads(f), "zipf_epoch_counters": json.loads(z),
       "rados_prepare_counters": json.loads(r)}
json.dump(res, open(out, "w"), indent=1)
for k in ("rbd_fill_counters", "zipf_epoch_counters", "rados_prepare_counters"):
    d = res[k]
    print(k, {x: d.get(x) for x in ("compress_success_count", "compress_rejected_count",
          "compressed", "compressed_allocated", "compressed_original",
          "rv_release_bytes", "rv_copy_bytes")}, file=sys.stderr)
print("->", out, file=sys.stderr)
PY
SCEN_FINISHED=1
for p in "$POOL" "$P2"; do ceph osd pool rm "$p" "$p" --yes-i-really-really-mean-it >/dev/null || true; done
