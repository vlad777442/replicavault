#!/usr/bin/env bash
# o03 — sequential rewrite (CLAUDE.md Phase 3; OW_CRITERIA.md Q2's o03 clause, Q3).
#
# One RBD image (layering) in a new pool, filled with 4 MiB writes. In one epoch:
# fio 1 MiB sequential overwrite of the whole image, twice. The second pass must
# retain nothing new. Evidence, from the disk: an offline record scan of every OSD
# between the passes (omap only, --no-read; inside the epoch) and the full scan after
# the second pass: per OSD, the epoch's record data bytes are the same after both.
# The rv_* counters before and after the second pass are reported too (OSD-side).
#
#   o03-seq-rewrite.sh [--image-gib 1] [--runs 1]
set -euo pipefail
IMG_GIB=1
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --image-gib) IMG_GIB=$2; shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
source "$(dirname "$0")/ocommon.sh"
ow_init o03 --runs 1 "${args[@]}"

for run in $(seq 1 "$RUNS"); do
  ow_run_begin "$run" "{\"image_gib\": $IMG_GIB}"
  POOL=o03-$TS-r$run
  ow_pool "$POOL" 32 rbd
  PREFIX=$(ow_rbd_image "$POOL" img "${IMG_GIB}G")
  PID=$(pool_id_of "$POOL")
  ow_fio_job fill "$POOL" img "$RUN_DIR/fill.json" --rw=write --bs=4M --iodepth=8
  wait_clean 900 || die "not clean after the fill"
  ow_holders "$POOL" "$RUN_DIR/holders.json"
  ow_manifest "$POOL" "$RUN_DIR/m0.jsonl"
  E=$(ow_wait_boundary)
  note epoch "$E"
  ow_fio_job pass1 "$POOL" img "$RUN_DIR/pass1.json" --rw=write --bs=1M --iodepth=8 \
    --write_iolog="$RUN_DIR/iolog-1" --randseed=$((run * 10 + 1))
  log "pass 1 done, $(ow_seconds_left "$E") s left in epoch $E"
  ow_counters "$RUN_DIR/counters-pass1.json"
  # the record scan between the passes (no restore, no fsck: it must fit in the epoch)
  RV_FSCK=off ow_offline "$PID" "$RUN_DIR/none" "$RUN_DIR/scan-mid"
  ow_check_epoch "$E" || die "the mid-epoch scan did not fit in epoch $E; use a smaller image"
  ow_counters "$RUN_DIR/counters-pass2-before.json"
  ow_fio_job pass2 "$POOL" img "$RUN_DIR/pass2.json" --rw=write --bs=1M --iodepth=8 \
    --write_iolog="$RUN_DIR/iolog-2" --randseed=$((run * 10 + 2))
  fit=true; ow_check_epoch "$E" || fit=false
  ow_counters "$RUN_DIR/counters-pass2.json"
  cat "$RUN_DIR/iolog-1" "$RUN_DIR/iolog-2" > "$RUN_DIR/iolog"
  python3 "$OWS/owrun.py" oplog-fio "$RUN_DIR/iolog" "$E" "$PREFIX" > "$RUN_DIR/ops.jsonl"
  ow_evaluate "$POOL" "$E" "$RUN_DIR/m0.jsonl" "$RUN_DIR/ops.jsonl" e1
  second=$(python3 - "$RUN_DIR/scan-mid" "$RUN_DIR/scan" "$E" "$RUN_DIR/counters-pass2-before.json" "$RUN_DIR/counters-pass2.json" "$MODE" <<'EOF'
import json, os, sys
mid, end, E, cb, ca, mode = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]
def per_osd(d):
    out = {}
    for f in os.listdir(d):
        if f.startswith("scan-") and f.endswith(".jsonl"):
            for x in map(json.loads, open(os.path.join(d, f))):
                if x["kind"] == "record" and x["epoch"] == E:
                    o = out.setdefault(str(x["osd"]), {"records": 0, "d_bytes": 0, "h_bytes": 0})
                    o["records"] += 1; o["d_bytes"] += x["d_bytes"]; o["h_bytes"] += x["h_bytes"]
    return out
a, b = per_osd(mid), per_osd(end)
cb, ca = json.load(open(cb)), json.load(open(ca))
ctr = {o: {k: ca[o].get(k, 0) - cb[o].get(k, 0) for k in ca[o] if k.startswith("rv_")} for o in ca}
same = all(a.get(o) == b.get(o) for o in set(a) | set(b))
print(json.dumps({"pass": same and (mode not in ("ow", "rc") or bool(a)), "after_pass1": a, "after_pass2": b,
                  "counter_delta_pass2": ctr}))
EOF
)
  ow_run_end "{\"epoch_fit\": $fit, \"image_bytes\": $((IMG_GIB << 30)), \"second_pass\": $second,
    \"pass1\": $(ow_fio_summary "$RUN_DIR/pass1.json"), \"pass2\": $(ow_fio_summary "$RUN_DIR/pass2.json")}"
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]
r["q2_pass"] = r["q2_pass"] and r["second_pass"]["pass"]
r["pass"] = r["pass"] and r["second_pass"]["pass"]
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
EOF
  ceph osd pool rm "$POOL" "$POOL" --yes-i-really-really-mean-it >/dev/null || log "pool rm $POOL failed"
done
POOL=o03
ow_finish
